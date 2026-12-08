"""Live first on 1 GPU: a live decode runs at once; a file job waits at its next step while any live decode runs.

The file job checks the gate before each Whisper window (about 30 s of audio) and each Pyannote batch, so a live final
waits for 1 file step at most. A live decode never waits for the file job.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager


class LiveFirst:
    def __init__(self):
        self._live = 0
        self._cv = threading.Condition()

    @contextmanager
    def live(self):
        with self._cv:
            self._live += 1
        try:
            yield
        finally:
            with self._cv:
                self._live -= 1
                self._cv.notify_all()

    def wait(self):
        with self._cv:
            self._cv.wait_for(lambda: self._live == 0)


def paced(items, gate):
    """Yield the items of a lazy iterator (faster-whisper segments); wait at the gate before each next item."""
    it = iter(items)
    while True:
        gate.wait()
        try:
            yield next(it)
        except StopIteration:
            return


class Hooked:
    """A pyannote Pipeline that always runs with a hook (called per segmentation and embedding batch)."""

    def __init__(self, pipeline, hook):
        self._pipeline = pipeline
        self._hook = hook

    def __call__(self, file, **kw):
        return self._pipeline(file, hook=self._hook, **kw)

    def __getattr__(self, name):  # _embedding and the rest, as the STT-A methods use them
        return getattr(self._pipeline, name)
