import unittest

from lyric_timing import spelling_matches


class SpellingAlignment(unittest.TestCase):
    def test_preserves_display_and_requires_both_tracks(self):
        for line, heard in [("Café éclair", "Cafe eclair"), ("ヒカリ", "ひかり")]:
            lines = ["Amber sails", line, "Quiet tide"]
            words = [(1, 2, lines[0]), (3, 4, heard), (6, 7, lines[2])]
            result = spelling_matches(lines, words, words, 10)
            self.assertIn("[00:03.000]" + line, result)
            for middle in ([], [(4, 5, heard)], words[1:2] + [(4, 5, heard)]):
                stem = words[:1] + middle + words[2:]
                self.assertIsNone(spelling_matches(lines, words, stem, 10))

    def test_retains_voicing(self):
        words = [(1, 2, "かくふ"), (4, 5, "ひかり")]
        self.assertIsNone(spelling_matches(["ガクフ", "ヒカリ"], words, words, 8))
