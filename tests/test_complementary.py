import unittest
from unittest.mock import patch

from lyric_timing import transcribe_lines


class ComplementaryTiming(unittest.TestCase):
    lines = ["Lanterns glow", "Copper bells", "Winter skies", "Quiet roads", "Morning sails"]

    def align(self, missing, shift=0):
        words = [(i * 3 + 1, i * 3 + 2, line) for i, line in enumerate(self.lines)]
        mix = words[:1] + words[2:]
        stem = [(a + shift, b + shift, line) for i, (a, b, line) in enumerate(words)
                if i != missing]
        attempts = []
        with patch("lyric_timing.transcript", side_effect=[mix, stem]) as read:
            self.assertIsNone(transcribe_lines(self.lines, "mix", 20, None, None, attempts=attempts))
            result = transcribe_lines(self.lines, "stem", 20, None, None, attempts=attempts)
            self.assertEqual(read.call_count, 2)
            return result

    def test_complementary_gaps(self):
        result = self.align(3)
        self.assertEqual([line.split("]")[-1] for line in result.splitlines()
                          if not line.endswith("]")], self.lines)
        self.assertIn("[00:04.000]Copper bells", result)

    def test_missing_or_disagreeing_evidence(self):
        self.assertIsNone(self.align(1))
        self.assertIsNone(self.align(3, 2))
