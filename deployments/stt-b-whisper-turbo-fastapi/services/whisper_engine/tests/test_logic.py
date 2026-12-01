import unittest

from speech_engine.logic import Turn, Word
from whisper_engine.logic import WHISPER_LANGS, join

W = [(" Hello", 0.0, 0.5, 0), (" there.", 0.6, 1.0, 0), (" Hi", 2.0, 2.4, 1), (" you.", 2.5, 2.9, 1)]


class JoinTest(unittest.TestCase):
    def test_two_speakers(self):
        turns, texts, words = join(W, [(0.0, 1.2, "A"), (1.9, 3.0, "B")])
        self.assertEqual([t.speaker for t in turns], ["A", "B"])
        self.assertEqual(texts, ["Hello there.", "Hi you."])
        self.assertEqual(words[0], [Word("Hello", 0.0, 0.5), Word("there.", 0.6, 1.0)])
        self.assertEqual((turns[1].start, turns[1].end), (2.0, 2.9))

    def test_most_overlap_wins(self):
        turns, _, _ = join([("x", 1.0, 2.0, 0)], [(0.0, 1.2, "A"), (1.2, 3.0, "B")])
        self.assertEqual(turns[0].speaker, "B")

    def test_word_in_a_gap_gets_the_nearest_turn(self):
        turns, _, _ = join([("x", 1.5, 1.6, 0)], [(0.0, 1.0, "A"), (1.8, 3.0, "B")])
        self.assertEqual(turns[0].speaker, "B")

    def test_no_speaker_turns_groups_by_segment(self):
        turns, texts, _ = join(W, [])
        self.assertEqual([t.speaker for t in turns], [None, None])
        self.assertEqual(texts, ["Hello there.", "Hi you."])

    def test_same_speaker_merges_across_segments(self):
        turns, texts, _ = join(W, [(0.0, 3.0, "A")])
        self.assertEqual(len(turns), 1)
        self.assertEqual(texts, ["Hello there. Hi you."])
        self.assertEqual(turns[0], Turn(0.0, 2.9, "A"))

    def test_no_words(self):
        self.assertEqual(join([], [(0.0, 1.0, "A")]), ([], [], []))

    def test_empty_word_text_is_dropped(self):
        turns, texts, words = join([(" ", 0.0, 0.1, 0), ("ok", 0.2, 0.3, 0)], [])
        self.assertEqual((texts, len(words[0])), (["ok"], 1))

    def test_languages(self):
        self.assertIn("pl", WHISPER_LANGS)
        self.assertIn("yue", WHISPER_LANGS)
        self.assertGreaterEqual(len(WHISPER_LANGS), 99)
