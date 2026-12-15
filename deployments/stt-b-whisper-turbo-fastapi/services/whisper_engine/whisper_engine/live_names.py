"""Library names of live speakers (spec: docs/specs/2026-12-15-stt-b-live-speakers-design.md, part 2). NumPy only.

1 LiveNames per session of /v1/listen/speakers. Each session speaker (the diarizer number) gets a voice centroid from
the embeddings of its turns. The speakers with MIN_SPEECH s or more of embedded speech go to speakers.assign() with the
known speakers of the Configure message: the same rules as the file flow (threshold 0.5, margin 0.05). Each change of
a match gives 1 SpeakerMatch message; a lost match gives "known": null.
"""
from __future__ import annotations

import numpy as np

from speech_engine import speakers

MIN_SPEECH = 10.0  # wrong-name gate (research 17): 5 s gave 1 short wrong name, 10 s gave none


class LiveNames:
    def __init__(self):
        self.wanted = False  # a Configure came: the session embeds its turns from now on
        self.pending = None  # the checked known_speakers of a Configure whose samples are not loaded yet (a resume loads them)
        self._known: dict[str, np.ndarray] = {}
        self._vectors: dict[int, list[np.ndarray]] = {}
        self._seconds: dict[int, float] = {}
        self._sent: dict[int, str] = {}  # speaker -> known id, as last sent

    def configure(self, known: dict[str, np.ndarray]) -> list[dict]:
        """ValueError when the vectors have other sizes (another embedding model): the old library stays."""
        sizes = {len(v) for v in known.values()} | {len(vs[0]) for vs in self._vectors.values()}
        if len(sizes) > 1:
            raise ValueError("the known_speakers vectors do not match the embedding model")
        self.wanted, self._known, self.pending = True, dict(known), None
        return self._update()

    def add_turn(self, speaker: int, vector: np.ndarray, seconds: float) -> list[dict]:
        if self._known and len(vector) != len(next(iter(self._known.values()))):
            # A wrong library must never end the transcription: names go off for this session.
            self._known, self._sent = {}, {}
            return [{"type": "Error", "message": "the known_speakers vectors do not match the embedding model; names are off"}]
        self._vectors.setdefault(speaker, []).append(vector)
        self._seconds[speaker] = self._seconds.get(speaker, 0.0) + seconds
        return self._update()

    def current(self) -> list[dict]:
        return [self._message(n, k) for n, k in sorted(self._sent.items())]

    def _centroids(self) -> dict[int, np.ndarray]:
        out = {}
        for n, vs in self._vectors.items():
            c = speakers.centroid(vs) if self._seconds[n] >= MIN_SPEECH else None
            if c is not None:
                out[n] = c
        return out

    def _message(self, n: int, k: str | None) -> dict:
        sim = None
        if k is not None:
            c, kv = speakers.centroid(self._vectors[n]), speakers.centroid([self._known[k]])
            sim = round(float(c @ kv), 3)
        return {"type": "SpeakerMatch", "speaker": n, "known": k, "similarity": sim}

    def _update(self) -> list[dict]:
        cents = self._centroids()
        mapping, _ = speakers.assign({str(n): c for n, c in cents.items()}, self._known, speakers.MARGIN) \
            if cents and self._known else ({}, [])
        new = {int(n): k for n, k in mapping.items()}
        changed = sorted(n for n in set(new) | set(self._sent) if new.get(n) != self._sent.get(n))
        self._sent = new
        return [self._message(n, new.get(n)) for n in changed]
