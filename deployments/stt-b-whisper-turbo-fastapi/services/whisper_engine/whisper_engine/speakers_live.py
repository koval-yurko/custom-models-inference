"""Live speakers of STT-B: the logic of WebSocket /v1/listen/speakers (research 17). NumPy only.

A SpeakerSession is a LiveSession (whisper_engine.live) plus a streaming diarizer (Nemotron 3 Diarization, see
whisper_engine/nemotron.py). It gets the same PCM as Whisper, and it adds "speaker" (an integer from 0, in order of
first arrival) to each word of each Results. The diarizer scores a 10 ms frame about 1 s after the frame; for the
newest words, peek() scores the open tail on a copy of the speaker cache (research 17, question 3).

Reconnect (question 5): at each final, the session keeps a snapshot (a copy of the diarizer, and the stream time of the
end of that final). After a drop, the client sends the audio with no final again; a new connection with the same session
id continues from the snapshot and skips the audio that the diarizer already has, so the speakers keep their numbers.

Library names (spec 2026-12-15-stt-b-live-speakers-design.md, part 2): after a Configure (names.wanted), each final
queues its turns of 1 speaker of TURN_MIN s or more; match() embeds them and gives the SpeakerMatch changes
(whisper_engine/live_names.py). The LiveNames object belongs to the session, so a resume keeps it.
"""
from __future__ import annotations

import time
from typing import Callable, Protocol

import numpy as np

from speech_engine.speakers import TURN_MAX, TURN_MIN
from whisper_engine.live import SR, LiveSession
from whisper_engine.live_names import LiveNames

FPS = 100  # diarizer frames per second
KEEP_SECONDS = 90.0  # committed frames kept: the open audio is at most 30 s (live.MAX_OPEN_SECONDS)
RESUME_SECONDS = 600.0


class Diarizer(Protocol):
    fed: int  # samples given to push(), in total
    committed: int  # frames scored for good, in total (they cover the first committed / FPS seconds)

    def push(self, samples: np.ndarray) -> None: ...  # 16 kHz float32; no compute
    def step(self) -> np.ndarray: ...  # run the complete chunks -> the new committed frames (frames x speakers)
    def peek(self) -> np.ndarray: ...  # the frames after the committed ones, up to the end of the audio (not kept)
    def copy(self) -> "Diarizer": ...


def word_speaker(probs: np.ndarray) -> int:
    """probs: frames x speakers of 1 word. The speaker with the highest mean; 0 for a word with no frame."""
    return int(np.argmax(probs.mean(0))) if len(probs) else 0


class SpeakerSession:
    """The LiveSession API (feed, partial, finalize, flush, stream_seconds) with speakers on the words."""

    def __init__(self, live: LiveSession, diar: Diarizer, embed: Callable[[list[np.ndarray]], list[np.ndarray]] | None = None,
                 base: float = 0.0, skip: int = 0, frames: np.ndarray | None = None, names: LiveNames | None = None):
        self.live, self.diar, self._embed = live, diar, embed
        self.names = names or LiveNames()
        self._audio, self._audio_start = np.zeros(0, np.float32), diar.fed  # the last KEEP_SECONDS fed to the diarizer
        self._turns: list[tuple[int, np.ndarray, float]] = []  # (speaker, clip, seconds) for match()
        self.base = base  # diarizer stream seconds at connection second 0
        self._skip = skip  # samples of this connection that the diarizer already has (a resume)
        self._frames = frames  # the last KEEP_SECONDS of committed frames
        self.snapshot = (diar.copy(), base, frames)

    @property
    def stream_seconds(self) -> float:
        return self.live.stream_seconds

    def feed(self, pcm: bytes) -> None:
        x = self.live.feed(pcm)
        if self._skip:
            n = min(self._skip, len(x))
            x, self._skip = x[n:], self._skip - n
        self.diar.push(x)
        self._audio = np.concatenate([self._audio, x])
        cut = len(self._audio) - int(KEEP_SECONDS * SR)
        if cut > 0:
            self._audio, self._audio_start = self._audio[cut:], self._audio_start + cut

    def _label(self, results: list[dict]) -> list[dict]:
        if not results:
            return results
        new = self.diar.step()
        self._frames = new if self._frames is None else np.concatenate([self._frames, new])[-int(KEEP_SECONDS * FPS):]
        tail = self.diar.peek()
        probs = np.concatenate([self._frames, tail]) if len(tail) else self._frames
        first = self.diar.committed - len(self._frames)  # diarizer frame of probs[0]
        for r in results:
            for w in r["channel"]["alternatives"][0]["words"]:
                a = max(0, round((self.base + w["start"]) * FPS) - first)
                b = max(a + 1, round((self.base + w["end"]) * FPS) - first)
                w["speaker"] = word_speaker(probs[a:b])
            if r["is_final"]:
                self.snapshot = (self.diar.copy(), self.base + r["start"] + r["duration"], self._frames)
                if self.names.wanted and self._embed is not None:
                    self._queue_turns(r["channel"]["alternatives"][0]["words"])
        return results

    def _queue_turns(self, words: list[dict]) -> None:
        """Runs of words of 1 speaker, TURN_MIN s or longer, cut to TURN_MAX; skipped when no longer in the kept audio."""
        runs: list[list[dict]] = []
        for w in words:
            if runs and runs[-1][-1]["speaker"] == w["speaker"]:
                runs[-1].append(w)
            else:
                runs.append([w])
        for run in runs:
            start, end = run[0]["start"], min(run[-1]["end"], run[0]["start"] + TURN_MAX)
            a = round((self.base + start) * SR) - self._audio_start
            b = round((self.base + end) * SR) - self._audio_start
            if end - start >= TURN_MIN and a >= 0 and b <= len(self._audio):
                self._turns.append((run[0]["speaker"], self._audio[a:b], end - start))

    def take_turns(self) -> list[tuple[int, np.ndarray, float]]:
        """The queued turns, for an embed outside the session lock; add_vectors() gives the results back."""
        turns, self._turns = self._turns, []
        return turns

    def put_back(self, turns: list[tuple[int, np.ndarray, float]]) -> None:
        """Turns whose embed did not finish (a drop): the end of the session or the next final embeds them."""
        self._turns[:0] = turns

    def add_vectors(self, turns: list[tuple[int, np.ndarray, float]], vectors: list[np.ndarray]) -> list[dict]:
        out = []
        for (n, _, sec), v in zip(turns, vectors):
            out += self.names.add_turn(n, v, sec)
        return out

    def match(self) -> list[dict]:
        """Embed the queued turns (1 embed call) -> the SpeakerMatch changes."""
        turns = self.take_turns()
        return self.add_vectors(turns, self._embed([c for _, c, _ in turns])) if turns else []

    def partial(self) -> list[dict]:
        return self._label(self.live.partial())

    def finalize(self) -> list[dict]:
        return self._label(self.live.finalize())

    def flush(self) -> list[dict]:
        return self._label(self.live.flush())


class ResumeStore:
    """session id -> (snapshot, time of the store). A snapshot lives RESUME_SECONDS."""

    def __init__(self, clock=time.monotonic):
        self._items: dict[str, tuple[tuple, float]] = {}
        self._clock = clock

    def put(self, sid: str, snapshot: tuple) -> None:
        self._items[sid] = (snapshot, self._clock())

    def take(self, sid: str) -> tuple | None:
        now = self._clock()
        for k in [k for k, (_, t) in self._items.items() if now - t > RESUME_SECONDS]:
            del self._items[k]
        item = self._items.pop(sid, None)
        return item[0] if item else None


def resume(live: LiveSession, snapshot: tuple, names: LiveNames,
           embed: Callable[[list[np.ndarray]], list[np.ndarray]] | None = None) -> SpeakerSession:
    """A new connection that continues a stored session: same diarizer state, same speaker numbers, same names."""
    diar, end, frames = snapshot
    return SpeakerSession(live, diar, embed, end, max(0, diar.fed - round(end * SR)), frames, names)
