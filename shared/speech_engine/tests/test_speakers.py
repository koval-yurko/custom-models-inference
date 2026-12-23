"""The matching rules of speakers.py, with small hand-made vectors."""
import unittest

import numpy as np

from speech_engine import speakers


def v(*x):
    return np.array(x, float)


class SpeakersTest(unittest.TestCase):
    def test_b64_round_trip(self):
        x = v(0.25, -1.5, 3.0)
        np.testing.assert_allclose(speakers.from_b64(speakers.to_b64(x)), x)

    def test_centroid_is_unit_mean_and_skips_zero_rows(self):
        c = speakers.centroid([v(2, 0), v(0, 5), v(0, 0)])
        np.testing.assert_allclose(c, v(1, 1) / np.sqrt(2))
        self.assertIsNone(speakers.centroid([v(0, 0)]))

    def test_one_to_one_best_first(self):
        mapping, info = speakers.assign({"A": v(1, 0.1), "B": v(0.1, 1)}, {"x": v(1, 0), "y": v(0, 1)})
        self.assertEqual(mapping, {"A": "x", "B": "y"})
        self.assertEqual([r["speaker"] for r in info], ["x", "y"])

    def test_below_threshold_stays_unknown(self):
        mapping, info = speakers.assign({"A": v(1, 1.2)}, {"x": v(1, -1)})  # cosine < 0
        self.assertEqual(mapping, {})
        self.assertEqual(info[0]["speaker"], None)
        self.assertEqual(info[0]["best"], "x")

    def test_near_tie_between_known_speakers_gives_no_name(self):
        # 20+ speakers: 2 similar voices in the library. A is near both, so no name is safer than a wrong one.
        mapping, _ = speakers.assign({"A": v(1, 1, 0)}, {"x": v(1, 0.95, 0), "y": v(0.95, 1, 0)})
        self.assertEqual(mapping, {})

    def test_near_tie_without_margin_takes_the_best(self):
        mapping, _ = speakers.assign({"A": v(1, 0.99, 0)}, {"x": v(1, 0.95, 0), "y": v(0.9, 1, 0)}, margin=0)
        self.assertEqual(mapping, {"A": "x"})

    def test_split_cluster_joins_its_known_speaker(self):
        mapping, _ = speakers.assign({"A": v(1, 0.05, 0), "B": v(1, 0.3, 0), "C": v(0, 0, 1)}, {"x": v(1, 0, 0)})
        self.assertEqual(mapping, {"A": "x", "B": "x"})

    def test_far_cluster_does_not_join(self):
        mapping, _ = speakers.assign({"A": v(1, 0), "B": v(1, 1.5)}, {"x": v(1, 0)})  # cosine of B about 0.55 < JOIN
        self.assertEqual(mapping, {"A": "x"})

    def test_zero_cluster_vector_is_ignored(self):
        mapping, info = speakers.assign({"A": v(0, 0)}, {"x": v(1, 0)})
        self.assertEqual((mapping, info[0]["best"]), ({}, None))

    def test_reassign_needs_margin(self):
        cents = {"known:x": v(1, 0), "spk": v(0, 1)}
        labels = speakers.reassign(["spk", "spk", "known:x", None], [v(1, 0.1), v(1, 0.95), None, v(1, 0)], cents)
        self.assertEqual(labels, ["known:x", "spk", "known:x", None])

    def test_reassign_with_one_speaker_does_nothing(self):
        self.assertEqual(speakers.reassign(["a"], [v(0, 1)], {"a": v(1, 0)}), ["a"])


if __name__ == "__main__":
    unittest.main()
