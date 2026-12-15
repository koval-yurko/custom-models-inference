"""Live commit policy of STT-B (spec: docs/specs/2026-12-07-stt-b-live-mode-design.md, part 1). NumPy only.

A LiveSession keeps the open audio (no final yet) and turns it into Deepgram-shaped Results:
- partial(): decode the open audio again. When it is longer than LONG_SECONDS, LocalAgreement-2 makes final the words
  that the last 2 decodes agree on and that end AGREE_MARGIN or more before the buffer end.
- finalize(): 1 final of the open audio (the client sent Finalize). Shorter than MIN_CHUNK_SECONDS: it waits.
  Silence over LONG_SECONDS is cut (no final), and open audio over MAX_OPEN_SECONDS is made final, so the buffer and
  the decode time stay bounded when the client sends no Finalize.
- flush(): 1 final of the open audio, any length (CloseStream, Reconnect).
Times are seconds from the start of the connection. The decoder is blocking; the route runs it in a thread.
"""
from __future__ import annotations

import os
import string
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from whisper_engine.logic import AsrWord

SR = 16000
PARTIAL_SECONDS = float(os.environ.get("LIVE_PARTIAL_SECONDS", "1.0"))  # a slower machine sets more
LONG_SECONDS = 12.0
AGREE_MARGIN = 1.0
MIN_CHUNK_SECONDS = 1.0
DETECT_SECONDS = 3.0
MAX_OPEN_SECONDS = 30.0  # no agreement for this long (changing hallucinations): make all open audio final
DOUBLE_SECONDS = 0.3  # after a cut, a first word that repeats the last final word and starts this early is its tail

# (16 kHz float32 mono, language or None) -> (words relative to the audio, language)
Asr = Callable[[np.ndarray, "str | None"], "tuple[list[AsrWord], str]"]


def _norm(text: str) -> str:
    return text.strip().strip(string.punctuation).lower()


def _word(text: str, start: float, end: float) -> dict:
    t = text.strip()
    # shortcut: confidence is 1.0, faster-whisper word probability is not passed through; add it to AsrWord when
    # Meetily uses confidence.
    return {"word": t.strip(string.punctuation).lower(), "punctuated_word": t, "start": round(start, 3),
            "end": round(end, 3), "confidence": 1.0}


class LiveSession:
    def __init__(self, asr: Asr, language: str | None):
        self._asr = asr
        self._auto = language is None
        self._language = language  # None until auto-detect locks it
        self._buf = np.zeros(0, np.float32)
        self._start = 0.0  # stream seconds of the open audio
        self._odd = b""
        self._fed = 0
        self._dirty = False
        self._prev: list[AsrWord] | None = None
        self._last = ""  # the last final word, until the next decode

    @property
    def stream_seconds(self) -> float:
        return self._fed / SR

    def _open_seconds(self) -> float:
        return len(self._buf) / SR

    def feed(self, pcm: bytes) -> np.ndarray:
        """-> the new samples (16 kHz float32), for the diarizer of /v1/listen/speakers."""
        data = self._odd + pcm
        n = len(data) // 2 * 2
        self._odd = data[n:]  # half a sample waits for the next frame
        if not n:
            return np.zeros(0, np.float32)
        samples = np.frombuffer(data[:n], "<i2").astype(np.float32) / 32768.0
        self._buf = np.concatenate([self._buf, samples])
        self._fed += len(samples)
        self._dirty = True
        return samples

    def _decode(self) -> tuple[list[AsrWord], str]:
        self._dirty = False
        words, lang = self._asr(self._buf, self._language)
        if words and self._last and _norm(words[0][0]) == self._last and words[0][1] < DOUBLE_SECONDS:
            words = words[1:]
        self._last = ""
        # Lock only on speech: on silence Whisper guesses a language (often "en").
        if self._auto and self._language is None and words and self._open_seconds() >= DETECT_SECONDS:
            self._language = lang
        return words, lang

    def _results(self, words: list[AsrWord], lang: str, duration: float, final: bool, from_finalize: bool) -> dict:
        ws = [_word(t, self._start + s, self._start + e) for t, s, e, _ in words if t.strip()]
        return {"type": "Results", "channel_index": [0, 1], "start": round(self._start, 3),
                "duration": round(duration, 3), "is_final": final, "speech_final": final and from_finalize,
                "from_finalize": from_finalize,
                "channel": {"alternatives": [{"transcript": " ".join(w["punctuated_word"] for w in ws),
                                              "confidence": 1.0, "language": lang, "words": ws}]}}

    def _cut(self, seconds: float) -> None:
        n = min(len(self._buf), int(round(seconds * SR)))
        self._buf = self._buf[n:]
        self._start += n / SR

    def _final_all(self, from_finalize: bool) -> list[dict]:
        words, lang = self._decode()
        out = self._results(words, lang, self._open_seconds(), True, from_finalize)
        self._cut(self._open_seconds())
        self._last = _norm(words[-1][0]) if words else ""
        self._prev = None
        return [out]

    def partial(self) -> list[dict]:
        if not self._dirty:
            return []
        prev = self._prev
        words, lang = self._decode()
        out = []
        open_end = self._open_seconds()
        if open_end > LONG_SECONDS and not words:
            self._cut(open_end - AGREE_MARGIN)  # silence: keep only the tail, a word may start in it
        elif open_end > LONG_SECONDS:
            keep = 0
            for a, b in zip(prev or [], words):
                if a[0] != b[0] or b[2] > open_end - AGREE_MARGIN:
                    break
                keep += 1
            if not keep and open_end > MAX_OPEN_SECONDS:
                out = [self._results(words, lang, open_end, True, False)]
                self._cut(open_end)
                self._prev = None
                return out
            if keep:
                # Cut in the gap after the last final word, never after the start of the next word.
                cut = words[keep - 1][2]
                if keep < len(words):
                    cut = min((cut + words[keep][1]) / 2, words[keep][1])
                self._last = _norm(words[keep - 1][0])
                out.append(self._results(words[:keep], lang, cut, True, False))
                self._cut(cut)
                words = [(t, s - cut, e - cut, i) for t, s, e, i in words[keep:]]
        self._prev = words
        out.append(self._results(words, lang, self._open_seconds(), False, False))
        return out

    def finalize(self) -> list[dict]:
        if self._open_seconds() < MIN_CHUNK_SECONDS:
            return []
        return self._final_all(True)

    def flush(self) -> list[dict]:
        if not len(self._buf):
            return []
        return self._final_all(False)


def metadata(request_id: str, duration: float) -> dict:
    return {"type": "Metadata", "request_id": request_id, "created": datetime.now(timezone.utc).isoformat(),
            "duration": round(duration, 3), "channels": 1}
