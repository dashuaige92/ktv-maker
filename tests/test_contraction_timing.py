import unittest

from lyric_timing import contraction_matches, match_recording


class ContractionTiming(unittest.TestCase):
    lines = ["I’ve", "We're", "They’ve"]
    mix = [(1, 1.4, "I"), (1.4, 2, "have"), (4, 5, "we are"), (7, 8, "they have")]

    def test_repeated_contractions_after_standard_matching_fails(self):
        words = [(i, i + 1, "I have") for i in (1, 4, 7)]
        lines = ["I’ve"] * 3
        self.assertIsNone(match_recording(lines, words, False, None, 10, None, []))
        result = match_recording(lines, words, False, None, 10, None, [words])
        self.assertEqual(result.count("I’ve"), 3)

    def test_preserves_published_words(self):
        stem = [*self.mix[:2], (4.1, 5, "we’re"), self.mix[-1]]
        result = contraction_matches(self.lines, self.mix, stem, 10)
        for start, line in zip((1, 4, 7), self.lines):
            self.assertIn(f"[00:0{start}.000]{line}", result)

    def test_requires_unique_agreeing_complete_tracks(self):
        for stem in (self.mix[:-1], self.mix + [(9, 10, "they have")],
                     self.mix[:-1] + [(8, 9, "they have")]):
            self.assertIsNone(contraction_matches(self.lines, self.mix, stem, 10))
