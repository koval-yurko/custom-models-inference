import unittest

import numpy as np

from whisper_engine.live_names import LiveNames

E0, E1 = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])


def match(speaker, known, similarity):
    return {"type": "SpeakerMatch", "speaker": speaker, "known": known, "similarity": similarity}


class LiveNamesTest(unittest.TestCase):
    def test_no_match_before_min_speech(self):
        n = LiveNames()
        n.configure({"K": E0})
        self.assertEqual(n.add_turn(0, E0, 9.0), [])

    def test_match_after_min_speech(self):
        n = LiveNames()
        n.configure({"K": E0})
        n.add_turn(0, E0, 9.0)
        self.assertEqual(n.add_turn(0, E0, 1.5), [match(0, "K", 1.0)])

    def test_unknown_voice_gets_no_match(self):
        n = LiveNames()
        n.configure({"K": E0})
        self.assertEqual(n.add_turn(1, E1, 11.0), [])

    def test_match_lost_sends_null(self):
        n = LiveNames()
        n.configure({"K": E0})
        n.add_turn(0, E0, 11.0)
        self.assertEqual(n.configure({}), [match(0, None, None)])

    def test_configure_again_sends_only_changes(self):
        n = LiveNames()
        n.configure({"K": E0})
        n.add_turn(0, E0, 11.0)
        self.assertEqual(n.configure({"K": E0}), [])

    def test_turns_before_configure_count(self):
        n = LiveNames()
        self.assertFalse(n.wanted)
        self.assertEqual(n.add_turn(0, E0, 11.0), [])
        self.assertEqual(n.configure({"K": E0}), [match(0, "K", 1.0)])
        self.assertTrue(n.wanted)

    def test_current_lists_matches(self):
        n = LiveNames()
        n.configure({"K": E0, "L": E1})
        n.add_turn(0, E0, 11.0)
        n.add_turn(1, E1, 11.0)
        self.assertEqual(n.current(), [match(0, "K", 1.0), match(1, "L", 1.0)])


    def test_configure_rejects_mixed_sizes(self):
        n = LiveNames()
        n.configure({"K": E0})
        n.add_turn(0, E0, 11.0)
        with self.assertRaises(ValueError):
            n.configure({"K": E0, "L": np.ones(2)})
        self.assertEqual(n.add_turn(0, E0, 1.0), [])  # the old library stays and still works
        self.assertEqual(n.current(), [match(0, "K", 1.0)])

    def test_configure_rejects_size_of_session_voices(self):
        n = LiveNames()
        n.add_turn(0, E0, 11.0)
        with self.assertRaises(ValueError):
            n.configure({"K": np.ones(2)})
        self.assertEqual(n.add_turn(0, E0, 1.0), [])

    def test_turn_size_differs_from_known_turns_names_off(self):
        n = LiveNames()
        n.configure({"K": np.ones(2)})
        out = n.add_turn(0, E0, 11.0)
        self.assertEqual([m["type"] for m in out], ["Error"])
        self.assertEqual(n.add_turn(0, E0, 11.0), [])
        self.assertEqual(n.current(), [])

if __name__ == "__main__":
    unittest.main()
