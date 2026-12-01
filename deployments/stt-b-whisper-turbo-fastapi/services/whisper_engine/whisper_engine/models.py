"""The real models of STT-B on the GPU: faster-whisper (Whisper large-v3-turbo, float16) and Pyannote community-1.
No unit test: it needs the GPU and the weights. API checked against faster-whisper 1.2.1 and pyannote.audio 4.1.1.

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
from whisper_engine.logic import AsrWord


class RealModels(stt_a.RealModels):
    def __init__(self):  # no super().__init__(): it would load the 3 STT-A models
        import torch
        from faster_whisper import WhisperModel
        from pyannote.audio import Pipeline

        self.torch = torch
        self.gpu = torch.cuda.get_device_name(0)
        root, uri = weights_root(os.environ)
        self.gcs = storage.Client() if uri else None
        if uri:
            stt_a.copy_weights(self.gcs, uri)
        self.whisper = WhisperModel(os.environ.get("WHISPER_DIR", "/opt/whisper"), device="cuda",
                                    compute_type="float16")
        self.pipeline = Pipeline.from_pretrained(str(root))
        self.pipeline.to(torch.device("cuda"))

    def asr(self, audio: np.ndarray, sr: int, language: str | None, vad: bool) -> tuple[list[AsrWord], str]:
        # faster-whisper takes a 16 kHz mono float32 array (pipeline.decode makes it).
        segments, info = self.whisper.transcribe(audio, language=language, word_timestamps=True, vad_filter=vad,
                                                 beam_size=5)
        words = [(w.word, float(w.start), float(w.end), i) for i, s in enumerate(segments) for w in (s.words or [])]
        return words, info.language
