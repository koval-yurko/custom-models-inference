import unittest

import numpy as np

import listen_client as lc
from listen_client import Transcript, finalize_latency, pending_from, speech_chunks

SR = 16000


def tone(seconds):
    t = np.arange(int(seconds * SR)) / SR
    return (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def zero(seconds):
    return np.zeros(int(seconds * SR), np.float32)


def final(start, duration, words):
    return {"type": "Results", "is_final": True, "start": start, "duration": duration,
            "channel": {"alternatives": [{"transcript": " ".join(w for w, _, _ in words),
                                          "words": [{"word": w, "punctuated_word": w, "start": s, "end": e}
                                                    for w, s, e in words]}]}}


class ListenClientTest(unittest.TestCase):
    def test_speech_chunks_split_on_silence(self):
        chunks = speech_chunks(np.concatenate([tone(1.0), zero(0.6), tone(1.0)]))
        self.assertEqual(len(chunks), 2)
        self.assertAlmostEqual(chunks[0][1], 1.0, delta=0.05)
        self.assertAlmostEqual(chunks[1][1], 2.6, delta=0.05)
        self.assertAlmostEqual(chunks[1][0], 1.6, delta=0.05)

    def test_speech_chunks_keep_short_pause(self):
        self.assertEqual(len(speech_chunks(np.concatenate([tone(1.0), zero(0.3), tone(1.0)]))), 1)

    def test_transcript_adds_offset(self):
        t = Transcript()
        self.assertTrue(t.add(final(0.0, 1.0, [("hi", 0.5, 0.9)]), 10.0))
        self.assertEqual(t.words[0]["start"], 10.5)
        self.assertEqual(t.end, 11.0)

    def test_transcript_drops_double_final(self):
        t = Transcript()
        t.add(final(0.0, 2.0, [("a", 0.1, 0.5), ("b", 1.0, 1.5)]), 0.0)
        self.assertFalse(t.add(final(0.0, 2.0, [("a", 0.1, 0.5), ("b", 1.0, 1.5)]), 0.0))
        self.assertTrue(t.add(final(0.0, 1.0, [("c", 0.2, 0.6)]), 2.0))
        self.assertEqual(t.text(), "a b c")

    def test_pending_from_last_final_end(self):
        self.assertEqual(pending_from(12.3), 12.3)
        self.assertEqual(pending_from(0.0), 0.0)

    def test_latency_matches_finalize_at_final_end(self):
        sent = [(2.0, 100.0), (2.5, 100.5), (6.0, 104.0)]  # (audio seconds at Finalize, send time)
        # The final of the second Finalize comes after the third Finalize was sent: FIFO or "last" is wrong.
        self.assertAlmostEqual(finalize_latency(2.5, sent, 104.2), 3.7)
        self.assertAlmostEqual(finalize_latency(6.0, sent, 104.4), 0.4)
        self.assertIsNone(finalize_latency(7.0, sent, 105.0))


if __name__ == "__main__":
    unittest.main()


class GatewayOnly(unittest.TestCase):
    """The client calls the gateway only, never the platform: the gateway key and the gateway wake route."""

    def test_headers_send_the_gateway_key(self):
        from unittest import mock
        with mock.patch.dict("os.environ", {"GATEWAY_API_KEY": "k1", "MODAL_PROXY_TOKEN_ID": "wk", "MODAL_PROXY_TOKEN_SECRET": "ws"}):
            self.assertEqual(lc.headers(), {"x-api-key": "k1"})

    def test_health_url_keeps_the_platform_prefix(self):
        self.assertEqual(lc.health_url("wss://gw.dev/modal/v1/listen?language=en"), "https://gw.dev/modal/health")
        self.assertEqual(lc.health_url("wss://gw.dev/v1/listen"), "https://gw.dev/health")
        self.assertEqual(lc.health_url("ws://127.0.0.1:8080/v1/listen"), "http://127.0.0.1:8080/health")
