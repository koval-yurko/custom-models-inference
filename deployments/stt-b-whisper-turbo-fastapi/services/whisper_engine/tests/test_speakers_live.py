import unittest

import numpy as np

from whisper_engine.live import SR, LiveSession
from whisper_engine.live_names import LiveNames
from whisper_engine.speakers_live import FPS, ResumeStore, SpeakerSession, resume, word_speaker


class FakeDiar:
    """Speaker (k // period) % 2 in second k of the stream. Commits whole 2 s blocks; peek() gives the rest."""

    def __init__(self, period=1):
        self.fed = self.committed = 0
        self.steps, self.period = 0, period

    def _probs(self, a, b):
        p = np.zeros((b - a, 8), np.float32)
        p[np.arange(b - a), (np.arange(a, b) // FPS // self.period) % 2] = 1.0
        return p

    def push(self, samples):
        self.fed += len(samples)

    def step(self):
        self.steps += 1
        end = self.fed * FPS // SR // 200 * 200
        out, self.committed = self._probs(self.committed, end), max(self.committed, end)
        return out

    def peek(self):
        return self._probs(self.committed, self.fed * FPS // SR)

    def copy(self):
        c = FakeDiar(self.period)
        c.fed, c.committed = self.fed, self.committed
        return c


def asr(audio, language):
    """1 word per full second: (" w<k>", k, k + 0.8)."""
    return [(f" w{k}", float(k), k + 0.8, 0) for k in range(int(len(audio) / SR))], "en"


def pcm(seconds):
    return np.zeros(int(round(seconds * SR)), np.int16).tobytes()


def words(results):
    return [(w["word"], w["speaker"]) for r in results for w in r["channel"]["alternatives"][0]["words"]]


class SpeakerSessionTest(unittest.TestCase):
    def test_word_speaker(self):
        p = np.zeros((4, 8))
        p[:, 3] = 0.9
        self.assertEqual(word_speaker(p), 3)
        self.assertEqual(word_speaker(np.zeros((0, 8))), 0)

    def test_words_get_speakers_from_committed_and_peek_frames(self):
        s = SpeakerSession(LiveSession(asr, "en"), FakeDiar())
        s.feed(pcm(3.7))  # 2 s committed: w2 (2.0 to 2.8 s) gets its speaker from the peek
        self.assertEqual(words(s.finalize()), [("w0", 0), ("w1", 1), ("w2", 0)])

    def test_partial_has_speakers_and_no_snapshot(self):
        s = SpeakerSession(LiveSession(asr, "en"), FakeDiar())
        first = s.snapshot
        s.feed(pcm(2.0))
        self.assertEqual(words(s.partial()), [("w0", 0), ("w1", 1)])
        self.assertIs(s.snapshot, first)

    def test_final_times_continue(self):
        s = SpeakerSession(LiveSession(asr, "en"), FakeDiar())
        s.feed(pcm(2.0))
        s.finalize()
        s.feed(pcm(2.0))
        self.assertEqual(words(s.finalize()), [("w0", 0), ("w1", 1)])  # stream seconds 2 and 3

    def test_resume_keeps_numbers_and_skips_audio_the_diarizer_has(self):
        s = SpeakerSession(LiveSession(asr, "en"), FakeDiar())
        s.feed(pcm(3.0))
        s.finalize()  # final ends at 3.0 s
        s.feed(pcm(1.5))  # no final: the client sends it again after the drop
        r = resume(LiveSession(asr, "en"), s.snapshot, s.names)
        self.assertEqual((r.base, r.diar.fed), (3.0, 3 * SR))
        r.feed(pcm(1.5))
        r.feed(pcm(1.0))
        self.assertEqual(r.diar.fed, int(5.5 * SR))  # the 1.5 s were not given to the diarizer twice
        self.assertEqual(words(r.finalize()), [("w0", 1), ("w1", 0)])  # stream seconds 3 and 4

    def test_no_results_no_diarizer_work(self):
        d = FakeDiar()
        s = SpeakerSession(LiveSession(asr, "en"), d)
        self.assertEqual(s.finalize(), [])
        self.assertEqual(d.steps, 0)


E0 = np.array([1.0, 0, 0])


class Embed:
    """Records the clip lengths (seconds); returns E0 per clip."""

    def __init__(self):
        self.calls = []

    def __call__(self, clips):
        self.calls.append([round(len(c) / SR, 2) for c in clips])
        return [E0 for _ in clips]


class NamesTest(unittest.TestCase):
    def session(self, period, configure=True):
        e = Embed()
        s = SpeakerSession(LiveSession(asr, "en"), FakeDiar(period), embed=e)
        if configure:
            s.names.configure({"K": E0})
        return s, e

    def test_final_queues_long_turn(self):
        s, e = self.session(20)
        s.feed(pcm(12.0))
        s.finalize()
        out = s.match()
        self.assertEqual(e.calls, [[11.8]])  # w0.start 0.0 to w11.end 11.8
        self.assertEqual(out, [{"type": "SpeakerMatch", "speaker": 0, "known": "K", "similarity": 1.0}])

    def test_short_turn_not_embedded(self):
        s, e = self.session(1)
        s.feed(pcm(8.0))
        s.finalize()
        self.assertEqual(s.match(), [])
        self.assertEqual(e.calls, [])

    def test_no_embed_without_configure(self):
        s, e = self.session(20, configure=False)
        s.feed(pcm(12.0))
        s.finalize()
        self.assertEqual(s.match(), [])
        self.assertEqual(e.calls, [])

    def test_resume_keeps_names(self):
        s, e = self.session(20)
        s.feed(pcm(12.0))
        s.finalize()
        s.match()
        r = resume(LiveSession(asr, "en"), s.snapshot, s.names, e)
        self.assertIs(r.names, s.names)
        self.assertEqual([m["known"] for m in r.names.current()], ["K"])


class ResumeStoreTest(unittest.TestCase):
    def test_take_once_and_expire(self):
        now = [0.0]
        st = ResumeStore(clock=lambda: now[0])
        st.put("a", ("snap",))
        self.assertEqual(st.take("a"), ("snap",))
        self.assertIsNone(st.take("a"))
        st.put("b", ("snap",))
        now[0] = 601.0
        self.assertIsNone(st.take("b"))


if __name__ == "__main__":
    unittest.main()
