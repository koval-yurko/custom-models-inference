"""The main work of STT-A: decode the audio, find the speaker turns, transcribe each turn, time each word.

Pyannote finds the turns first. With known speakers (the speaker library), speakers.py names the clusters and fixes
turns. Qwen3-ASR transcribes each turn, and each word gets the speaker of its turn.
The aligner times the words in its 11 languages; other languages get estimated times. The rules (turns, request,
answer) are in logic.py; the 3 real models are in models.py. Spec: docs/specs/2026-11-21-stt-a-design.md.
"""
from __future__ import annotations

import subprocess
import tempfile
import traceback
from typing import Protocol

import numpy as np

from speech_engine import speakers
from speech_engine.logic import (
    ALIGNER_LANGS, LANG_CODES, LANGS, BadRequest, Job, Turn, Word, build_response, check_duration, estimate_words,
    label_speakers, longest_clip, make_turns,
)

SR = 16000
NAMES = frozenset(LANGS.values())


class Models(Protocol):
    def diarize(self, audio: np.ndarray, sr: int, num_speakers: int | None = None
                ) -> tuple[list[tuple[float, float, str]], dict[str, np.ndarray]]: ...  # (segments, label -> embedding)
    def embed(self, clips: list[np.ndarray], sr: int) -> list[np.ndarray]: ...
    def transcribe(self, clips: list[np.ndarray], sr: int, language: str | None) -> list[tuple[str, str]]: ...
    def align(self, clip: np.ndarray, sr: int, text: str, language: str) -> list[Word]: ...
    def read_audio(self, uri: str) -> bytes: ...


def decode(data: bytes, max_seconds: float = 1801) -> tuple[np.ndarray, int]:
    """Any ffmpeg format to 16 kHz mono float32. A file, not a pipe: m4a and mp4 need a seekable input.
    -t stops after max_seconds (1 s over the check_duration limit), so a very long upload does not decode in full."""
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        p = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", f.name, "-t", str(max_seconds),
                            "-f", "f32le", "-ac", "1", "-ar", str(SR), "pipe:1"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise BadRequest(f"audio does not decode: {p.stderr.decode(errors='replace').strip()[:200]}")
    return np.frombuffer(p.stdout, np.float32), SR


def _cut(audio: np.ndarray, sr: int, start: float, end: float) -> np.ndarray:
    return audio[int(start * sr):int(end * sr)]


def _first_name(language: str) -> str | None:
    name = (language or "").split(",")[0].strip()
    return name if name in NAMES else None


def _word_times(m: Models, turn: Turn, clip: np.ndarray, sr: int, text: str, language: str | None) -> list[Word]:
    if not text:
        return []
    if language in ALIGNER_LANGS:
        try:
            aligned = m.align(clip, sr, text, language)
            if aligned:
                return [Word(w.text, round(w.start + turn.start, 3), round(w.end + turn.start, 3)) for w in aligned]
        except Exception:  # noqa: BLE001 - estimated times are better than HTTP 500
            traceback.print_exc()
    return estimate_words(text, turn.start, turn.end)


def _sample_vectors(m: Models, job: Job, sr: int) -> tuple[dict[str, np.ndarray], dict[str, str], list[str]]:
    """-> (speaker id -> centroid, sample id -> new embedding (base64, for the cache), ids of samples that failed)."""
    vectors: dict[str, list[np.ndarray]] = {k.id: [] for k in job.known}
    todo, failed = [], []
    for k in job.known:
        for x in k.samples:
            try:
                if x.embedding:
                    vectors[k.id].append(speakers.from_b64(x.embedding))
                else:
                    clip, _ = decode(m.read_audio(x.uri), speakers.SAMPLE_MAX)
                    todo.append((k.id, x.id, clip))
            except Exception:  # noqa: BLE001 - a deleted or expired sample must not stop the transcription
                traceback.print_exc()
                failed.append(x.id)
    new = {}
    if todo:
        for (kid, sid, _), v in zip(todo, m.embed([c for _, _, c in todo], sr)):
            vectors[kid].append(v)
            new[sid] = speakers.to_b64(v)
    centroids = {k: c for k, c in ((k, speakers.centroid(vs)) for k, vs in vectors.items()) if c is not None}
    return centroids, new, failed


def _identify(m: Models, job: Job, audio: np.ndarray, sr: int, turns: list[Turn],
              clusters: dict[str, np.ndarray]) -> dict:
    """Rename and move turns in place. -> speaker_match (for the answer: no audio, only ids and numbers)."""
    known, new, failed = _sample_vectors(m, job, sr)
    # Labels: speakers of the last chunk. 2 of them near 1 voice are 1 person split in 2, so take the best, not none.
    mapping, info = speakers.assign(clusters, known, 0 if any(k.label for k in job.known) else speakers.MARGIN)
    for t in turns:
        if t.speaker in mapping:
            t.speaker = speakers.KNOWN + mapping[t.speaker]
    # The speakers of this file: the matched known speakers and the clusters left without a name. A known speaker uses
    # its clusters of this file, not its library centroid: voices of 1 recording (same mic, same room) match better.
    cents = {speakers.KNOWN + s: speakers.centroid([clusters[c] for c, m in mapping.items() if m == s])
             for s in set(mapping.values())}
    cents.update({c: u for c, u in ((c, speakers._unit(v)) for c, v in clusters.items() if c not in mapping)
                  if u is not None})
    long = [i for i, t in enumerate(turns) if t.end - t.start >= speakers.TURN_MIN]
    vecs: list[np.ndarray | None] = [None] * len(turns)
    if long and len(cents) > 1:
        clips = [_cut(audio, sr, turns[i].start, min(turns[i].end, turns[i].start + speakers.TURN_MAX)) for i in long]
        for i, v in zip(long, m.embed(clips, sr)):
            vecs[i] = v
    labels = speakers.reassign([t.speaker for t in turns], vecs, cents)
    moved = sum(a != t.speaker for a, t in zip(labels, turns))
    for t, label in zip(turns, labels):
        t.speaker = label
    return {"clusters": info, "moved_turns": moved, "sample_embeddings": new, "failed_samples": failed}


def transcribe(m: Models, job: Job) -> dict:
    audio, sr = decode(job.data if job.data is not None else m.read_audio(job.uri))
    total = len(audio) / sr
    check_duration(total)
    segments, clusters = m.diarize(audio, sr, job.num_speakers) if job.diarize else ([], {})
    turns = make_turns(segments, total, job.diarize)
    if not turns:
        return {**build_response([], [], [], {}, job), "language": LANG_CODES.get(job.language or "", ""),
                "audio_seconds": round(total, 3),
                **({"speakers": speakers.carry(job, clusters, None, {})} if job.vectors else {})}
    match = _identify(m, job, audio, sr, turns, clusters) if job.diarize and job.known else None
    language = job.language
    if language is None:  # detect 1 time: short turns detect badly
        start, end = longest_clip(turns)
        language = _first_name(m.transcribe([_cut(audio, sr, start, end)], sr, None)[0][1])
    clips = [_cut(audio, sr, t.start, t.end) for t in turns]
    results = m.transcribe(clips, sr, language)
    texts = [text.strip() for text, _ in results]
    if job.diarize or job.words:  # only annotations need word times: skip the aligner (GPU time) otherwise
        words = [_word_times(m, t, c, sr, text, language or _first_name(lang))
                 for t, c, text, (_, lang) in zip(turns, clips, texts, results)]
    else:
        words = [[] for _ in turns]
    # language: the ISO code of the given or detected language ("" when unknown), as STT-B sends the Whisper code.
    labels = label_speakers(turns, job.names)
    out = {**build_response(turns, texts, words, labels, job), "language": LANG_CODES.get(language or "", ""),
           "audio_seconds": round(total, 3)}
    if match is not None:
        # The cluster ids of Pyannote become the labels of the answer, so the numbers can be read next to the transcript.
        for row in match["clusters"]:
            row["label"] = job.names[speakers.KNOWN + row["speaker"]] if row["speaker"] else labels.get(row["cluster"])
        out["speaker_match"] = match
    if job.vectors:
        out["speakers"] = speakers.carry(job, clusters, match, labels)
    return out
