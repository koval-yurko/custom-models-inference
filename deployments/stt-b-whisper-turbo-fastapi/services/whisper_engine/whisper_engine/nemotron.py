"""Streaming diarizer of /v1/listen/speakers: Nemotron 3 Diarization (Transformers streaming API, research 17).

1 NemotronStream per live session; the model and the processor are shared. Mode "low_latency": 1 step per 0.72 s of
audio, a frame is scored about 1.04 s after it. peek() scores the open tail on a copy of the speaker cache, as if the
audio ended there, and keeps nothing. Each model call runs inside LiveFirst.live(): a file job waits for it.
API checked against transformers 5.27.1 (local spike, research 17).
No unit test: it needs torch and the weights. speakers_live.SpeakerSession has the tested logic.
"""
from __future__ import annotations

import copy

import numpy as np

SR = 16000


class NemotronStream:
    def __init__(self, model, processor, gate, torch):
        self._m, self._p, self._gate, self._torch = model, processor, gate, torch
        self._buf = np.zeros(0, np.float32)  # audio not yet cut off (the next chunk and its look-back)
        self._off = 0  # stream sample of self._buf[0]
        self._mel = 0  # mel frames done
        self._first = True
        self._cache = None
        self.fed = 0
        self.committed = 0

    def push(self, samples: np.ndarray) -> None:
        self._buf = np.concatenate([self._buf, samples])
        self.fed += len(samples)

    def _run(self, audio: np.ndarray, first: bool, last: bool, cache):
        kw = {"is_last_audio_chunk": True} if last else {}
        inputs = self._p(audio, sampling_rate=SR, is_streaming=True, is_first_audio_chunk=first, **kw)
        with self._gate.live(), self._torch.inference_mode():
            out = self._m(**inputs.to(self._m.device), speaker_cache=cache)
        return out, self._torch.sigmoid(out.logits[0].float()).cpu().numpy()

    def step(self) -> np.ndarray:
        p, frames = self._p, []
        while True:
            n = p.num_samples_first_audio_chunk if self._first else p.num_samples_per_audio_chunk
            start = 0 if self._first else p.audio_chunk_start(self._mel) - self._off
            if start + n > len(self._buf):
                break
            out, probs = self._run(self._buf[start:start + n], self._first, False, self._cache)
            self._cache, self._first = out.speaker_cache, False
            frames.append(probs)
            self._mel += p.num_mel_frames_per_step
            cut = p.audio_chunk_start(self._mel) - self._off
            self._buf, self._off = self._buf[cut:], self._off + cut
        new = np.concatenate(frames) if frames else np.zeros((0, self._m.config.head_config.num_speakers), np.float32)
        self.committed += len(new)
        return new

    def peek(self) -> np.ndarray:
        rest = self._buf[0 if self._first else self._p.audio_chunk_start(self._mel) - self._off:]
        if not len(rest):
            return np.zeros((0, self._m.config.head_config.num_speakers), np.float32)
        return self._run(rest, self._first, True, copy.deepcopy(self._cache))[1]

    def copy(self) -> "NemotronStream":
        c = copy.copy(self)
        c._buf, c._cache = self._buf.copy(), copy.deepcopy(self._cache)
        return c
