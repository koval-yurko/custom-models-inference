"""The main work of STT-B: decode, Whisper on the whole file (word times), Pyannote turns, then the join.

Whisper sees the whole file, so it has the full context. Each word gets the speaker of the turn with the most overlap
(logic.join). With known speakers (the speaker library), the STT-A code names the Pyannote clusters and fixes
turns before the join. The STT-A code also decodes the audio and builds the answer. The real models are in models.py.
Spec: docs/specs/2026-11-28-stt-b-design.md.
"""
from __future__ import annotations

import time
from typing import Protocol

import numpy as np

from speech_engine import speakers
from speech_engine.logic import Job, Turn, build_response, check_duration, label_speakers
from speech_engine.pipeline import _identify, decode
from whisper_engine.logic import MAX_SECONDS, MODEL, AsrWord, join


class Models(Protocol):
    def asr(self, audio: np.ndarray, sr: int, language: str | None, vad: bool) -> tuple[list[AsrWord], str]: ...
    def diarize(self, audio: np.ndarray, sr: int, num_speakers: int | None = None
                ) -> tuple[list[tuple[float, float, str]], dict[str, np.ndarray]]: ...  # (segments, label -> embedding)
    def embed(self, clips: list[np.ndarray], sr: int) -> list[np.ndarray]: ...
    def read_audio(self, uri: str) -> bytes: ...


def transcribe(m: Models, job: Job) -> dict:
    timings, t = {}, time.monotonic()

    def lap(step):
        nonlocal t
        now = time.monotonic()
        timings[step] = round(now - t, 3)
        t = now

    audio, sr = decode(job.data if job.data is not None else m.read_audio(job.uri), MAX_SECONDS + 1)
    total = len(audio) / sr
    check_duration(total, MAX_SECONDS)
    lap("decode")
    words, language = m.asr(audio, sr, job.language, job.vad)
    lap("asr")
    segments, clusters = m.diarize(audio, sr, job.num_speakers) if job.diarize else ([], {})
    match = None
    if segments and job.known:  # the STT-A speaker library step, on the Pyannote turns
        seg_turns = [Turn(a, b, spk) for a, b, spk in segments]
        match = _identify(m, job, audio, sr, seg_turns, clusters)
        segments = [(t.start, t.end, t.speaker) for t in seg_turns]
    lap("diarize")
    turns, texts, per_turn = join(words, segments)
    labels = label_speakers(turns, job.names)
    answer = build_response(turns, texts, per_turn, labels, job)
    lap("join")
    # timings: seconds per step, so the real-time factor is audio_seconds / sum(timings).
    out = {**answer, "model": MODEL, "language": language, "audio_seconds": round(total, 3), "timings": timings}
    if match is not None:  # as STT-A: the cluster rows get the labels of the answer
        for row in match["clusters"]:
            row["label"] = job.names[speakers.KNOWN + row["speaker"]] if row["speaker"] else labels.get(row["cluster"])
        out["speaker_match"] = match
    if job.vectors:
        out["speakers"] = speakers.carry(job, clusters, match, labels)
    return out
