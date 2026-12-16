"""The real models of STT-B on the GPU: faster-whisper (Whisper large-v3-turbo, float16 by default) and Pyannote community-1.
No unit test: it needs the GPU and the weights. API checked against faster-whisper 1.2.1 and pyannote.audio 4.1.1.

Whisper has 2 workers: a live decode (live_asr, whisper_engine/listen.py) and a file decode run at the same time.
Live first (whisper_engine/priority.py): the file job waits before each Whisper window and Pyannote batch while a live
decode runs.

The live route /v1/listen/speakers also uses Nemotron 3 Diarization (DIAR_DIR in the image, Transformers, float32):
1 NemotronStream per session (whisper_engine/nemotron.py), the model is shared.

Whisper is in the image (WHISPER_DIR, Dockerfile). Pyannote comes from the STT-A copy: MODEL or AIP_STORAGE_URI points
at the pyannote folder itself (a local path, or gs:// that copy_weights copies to /tmp/models first).
diarize(), embed() and read_audio() are the STT-A methods (embed() needs self.pipeline and self.torch).
"""
from __future__ import annotations

import os

import numpy as np
from google.cloud import storage

from speech_engine import models as stt_a
from speech_engine.logic import weights_root
from whisper_engine.logic import AsrWord, device_of, speech_words
from whisper_engine.nemotron import NemotronStream
from whisper_engine.priority import Hooked, LiveFirst, paced


class RealModels(stt_a.RealModels):
    def __init__(self):  # no super().__init__(): it would load the 3 STT-A models
        import torch
        from faster_whisper import WhisperModel
        from pyannote.audio import Pipeline
        from transformers import AutoModelForAudioFrameClassification, AutoProcessor

        self.torch = torch
        device, compute = device_of(os.environ)
        self.device = device
        self.gpu = torch.cuda.get_device_name(0) if device == "cuda" else device
        root, uri = weights_root(os.environ)
        self.gcs = storage.Client() if uri else None
        if uri:
            stt_a.copy_weights(self.gcs, uri)
        self.whisper = WhisperModel(os.environ.get("WHISPER_DIR", "/opt/whisper"), device=device,
                                    compute_type=compute, num_workers=2)
        self.gate = LiveFirst()
        diar_dir = os.environ.get("DIAR_DIR", "/opt/nemotron-diar")
        self.diar_proc = AutoProcessor.from_pretrained(diar_dir)
        self.diar_proc.set_streaming_mode("low_latency")  # 1.04 s; the peek covers the newest words (research 17)
        self.diar_model = AutoModelForAudioFrameClassification.from_pretrained(diar_dir).eval().to(device)
        pipeline = Pipeline.from_pretrained(str(root))
        pipeline.to(torch.device(device))
        self.pipeline = Hooked(pipeline, lambda *a, **k: self.gate.wait())  # the STT-A diarize() calls it
        if device != "cuda":  # the first decode compiles the kernels: do it before the first request
            list(self.whisper.transcribe(np.zeros(2 * 16000, np.float32), language="en", beam_size=5)[0])

    def diarize(self, audio, sr, num_speakers=None):
        out = super().diarize(audio, sr, num_speakers)
        if self.device == "mps":  # Pyannote batches leave the MPS cache full
            self.torch.mps.empty_cache()
        return out

    def asr(self, audio: np.ndarray, sr: int, language: str | None, vad: bool) -> tuple[list[AsrWord], str]:
        # faster-whisper takes a 16 kHz mono float32 array (pipeline.decode makes it).
        segments, info = self.whisper.transcribe(audio, language=language, word_timestamps=True, vad_filter=vad,
                                                 beam_size=5)
        words = [(w.word, float(w.start), float(w.end), i) for i, s in enumerate(paced(segments, self.gate))
                 for w in (s.words or [])]
        return words, info.language

    def live_asr(self, audio: np.ndarray, language: str | None) -> tuple[list[AsrWord], str]:
        # VAD on: without it, Whisper writes "Thank you." on silence and quiet noise with no_speech_prob 0.0 (measured
        # on CPU, turbo int8); with it, silence skips the decode and speech keeps the same words and times.
        # No previous text: each decode starts again from the start of the open audio.
        with self.gate.live():  # the segments are lazy: the decode runs inside speech_words()
            segments, info = self.whisper.transcribe(audio, language=language, word_timestamps=True, vad_filter=True,
                                                     beam_size=5, condition_on_previous_text=False)
            return speech_words(segments), info.language

    def diar_session(self) -> NemotronStream:
        return NemotronStream(self.diar_model, self.diar_proc, self.gate, self.torch)
