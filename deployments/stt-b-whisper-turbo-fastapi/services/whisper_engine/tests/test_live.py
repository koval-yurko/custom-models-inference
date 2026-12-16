import importlib
import os
import unittest
from datetime import datetime
from unittest import mock

import numpy as np

from whisper_engine import live
from whisper_engine.live import MAX_OPEN_SECONDS, SR, LiveSession, metadata


class PartialSecondsTest(unittest.TestCase):
    def test_partial_seconds_from_env(self):
        with mock.patch.dict(os.environ, {"LIVE_PARTIAL_SECONDS": "2"}):
            self.assertEqual(importlib.reload(live).PARTIAL_SECONDS, 2.0)
        self.assertEqual(importlib.reload(live).PARTIAL_SECONDS, 1.0)


class FakeAsr:
    """1 word per full second of the decoded audio: (" w<k>", k, k + 0.8, 0)."""

    def __init__(self, words=None):
        self.calls, self.words = [], words

    def __call__(self, audio, language):
        self.calls.append((round(len(audio) / SR, 3), language))
        if self.words is not None:
            return list(self.words), language or "uk"
        return [(f" w{k}", float(k), k + 0.8, 0) for k in range(int(len(audio) / SR))], language or "uk"


def pcm(seconds):
    return np.zeros(int(round(seconds * SR)), np.int16).tobytes()


def alt(result):
    return result["channel"]["alternatives"][0]


class LiveSessionTest(unittest.TestCase):
    def test_feed_converts_int16_to_float32(self):
        asr = FakeAsr([])
        s = LiveSession(asr, "en")
        s.feed(b"\x00\x40")
        self.assertEqual(s._buf.dtype, np.float32)
        self.assertEqual(s._buf.tolist(), [0.5])

    def test_feed_odd_byte_count_keeps_half_sample(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(b"\x00\x40\x00")
        s.feed(b"\x40")
        self.assertEqual(s._buf.tolist(), [0.5, 0.5])
        self.assertAlmostEqual(s.stream_seconds, 2 / SR)

    def test_partial_then_final_replaces(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(2.0))
        p = s.partial()[0]
        self.assertEqual(p["type"], "Results")
        self.assertIs(p["is_final"], False)
        self.assertEqual(alt(p)["transcript"], "w0 w1")
        f = s.finalize()[0]
        self.assertIs(f["is_final"], True)
        self.assertIs(f["from_finalize"], True)
        self.assertIs(f["speech_final"], True)
        self.assertEqual((f["start"], f["duration"]), (0.0, 2.0))
        self.assertEqual(f["channel_index"], [0, 1])

    def test_no_new_audio_no_partial(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(2.0))
        s.partial()
        self.assertEqual(s.partial(), [])

    def test_final_times_continue_after_first_final(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(2.0))
        s.finalize()
        s.feed(pcm(2.0))
        f = s.finalize()[0]
        self.assertEqual([w["start"] for w in alt(f)["words"]], [2.0, 3.0])
        self.assertEqual(f["start"], 2.0)

    def test_short_chunk_joins_next(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(0.5))
        self.assertEqual(s.finalize(), [])
        s.feed(pcm(1.5))
        out = s.finalize()
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["start"], out[0]["duration"]), (0.0, 2.0))

    def test_flush_sends_short_chunk(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(0.5))
        out = s.flush()
        self.assertEqual(len(out), 1)
        self.assertIs(out[0]["is_final"], True)
        self.assertIs(out[0]["from_finalize"], False)

    def test_finalize_with_no_audio_sends_nothing(self):
        s = LiveSession(FakeAsr(), "en")
        self.assertEqual(s.finalize(), [])
        self.assertEqual(s.flush(), [])

    def test_silent_chunk_final_is_empty(self):
        s = LiveSession(FakeAsr([]), "en")
        s.feed(pcm(2.0))
        f = s.finalize()[0]
        self.assertEqual(alt(f)["transcript"], "")
        self.assertEqual(alt(f)["words"], [])
        s.feed(pcm(1.0))
        self.assertEqual(s.finalize()[0]["start"], 2.0)

    def test_auto_language_locks_after_3s(self):
        asr = FakeAsr()
        s = LiveSession(asr, None)
        s.feed(pcm(2.0))
        s.partial()
        s.feed(pcm(1.0))
        p = s.partial()[0]
        s.feed(pcm(1.0))
        s.partial()
        self.assertEqual(asr.calls, [(2.0, None), (3.0, None), (4.0, "uk")])
        self.assertEqual(alt(p)["language"], "uk")

    def test_fixed_language_is_passed(self):
        asr = FakeAsr()
        s = LiveSession(asr, "pl")
        s.feed(pcm(2.0))
        s.partial()
        s.finalize()
        self.assertEqual([c[1] for c in asr.calls], ["pl", "pl"])

    def test_long_buffer_commits_agreed_words(self):
        s = LiveSession(FakeAsr(), "en")
        s.feed(pcm(13.0))
        first = s.partial()
        self.assertEqual([r["is_final"] for r in first], [False])
        s.feed(pcm(0.1))
        out = s.partial()
        self.assertEqual([r["is_final"] for r in out], [True, False])
        final, rest = out
        self.assertIs(final["from_finalize"], False)
        self.assertTrue(all(w["end"] <= 13.1 - 1.0 for w in alt(final)["words"]))
        self.assertEqual(alt(final)["transcript"], " ".join(f"w{k}" for k in range(12)))
        self.assertEqual(alt(rest)["transcript"], "w12")
        self.assertAlmostEqual(rest["start"], 11.9)  # the cut is in the middle of the gap after the last final word
        self.assertAlmostEqual(final["duration"], 11.9)
        self.assertAlmostEqual(alt(rest)["words"][0]["start"], 12.0)

    def test_commit_cut_keeps_next_word_onset(self):
        # Whisper puts the end of w1 after the start of w2 (overlap): a cut at the w1 end would clip w2.
        script = iter([[(" a", 0.0, 0.5, 0), (" w1", 5.0, 11.6, 0), (" w2", 11.5, 12.6, 0)]] * 2)
        s = LiveSession(lambda audio, lang: (next(script), "en"), "en")
        s.feed(pcm(13.0))
        s.partial()
        s.feed(pcm(0.1))
        final, _ = s.partial()
        self.assertEqual(alt(final)["transcript"], "a w1")
        self.assertLessEqual(s._start, 11.5)  # the open audio still holds all of w2

    def test_no_double_word_after_commit(self):
        # After the cut, Whisper hears the tail of the last final word again at the buffer start.
        calls = iter([
            [(f" w{k}", float(k), k + 0.8, 0) for k in range(13)],
            [(f" w{k}", float(k), k + 0.8, 0) for k in range(13)],
            [(" w11", 0.0, 0.05, 0), (" w12", 0.1, 0.9, 0)],
        ])
        s = LiveSession(lambda audio, lang: (next(calls), "en"), "en")
        s.feed(pcm(13.0))
        s.partial()
        s.feed(pcm(0.1))
        s.partial()
        s.feed(pcm(0.1))
        f = s.finalize()[0]
        self.assertEqual(alt(f)["transcript"], "w12")

    def test_silence_does_not_grow_buffer(self):
        s = LiveSession(FakeAsr([]), "en")
        s.feed(pcm(13.0))
        s.partial()
        s.feed(pcm(0.1))
        out = s.partial()
        self.assertTrue(all(not alt(r)["transcript"] for r in out))
        self.assertAlmostEqual(s._start, 12.0)  # the silence before the last AGREE_MARGIN is cut
        self.assertLessEqual(s._open_seconds(), 1.1 + 1e-6)

    def test_no_agreement_flushes_at_cap(self):
        n = iter(range(1000))
        s = LiveSession(lambda audio, lang: ([(f" x{next(n)}", 0.0, 0.5, 0)], "en"), "en")
        s.feed(pcm(MAX_OPEN_SECONDS + 0.5))
        out = s.partial()
        self.assertEqual([r["is_final"] for r in out], [True])
        self.assertIs(out[0]["from_finalize"], False)
        self.assertEqual(s._open_seconds(), 0.0)

    def test_auto_language_does_not_lock_on_silence(self):
        asr = FakeAsr([])
        s = LiveSession(asr, None)
        s.feed(pcm(3.0))
        s.partial()
        s.feed(pcm(1.0))
        s.partial()
        self.assertEqual([c[1] for c in asr.calls], [None, None])

    def test_word_fields(self):
        s = LiveSession(FakeAsr([(" Hello,", 0.1, 0.5, 0)]), "en")
        s.feed(pcm(1.0))
        a = alt(s.finalize()[0])
        self.assertEqual(a["words"], [{"word": "hello", "punctuated_word": "Hello,", "start": 0.1, "end": 0.5,
                                       "confidence": 1.0}])
        self.assertEqual(a["language"], "en")
        self.assertEqual(a["transcript"], "Hello,")

    def test_metadata_shape(self):
        m = metadata("r1", 12.5)
        self.assertEqual((m["type"], m["request_id"], m["duration"], m["channels"]), ("Metadata", "r1", 12.5, 1))
        datetime.fromisoformat(m["created"])


if __name__ == "__main__":
    unittest.main()
