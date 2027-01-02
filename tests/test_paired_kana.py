import unittest

from lyric_timing import paired_kana_timing


class PairedKanaTests(unittest.TestCase):
    lines = ["あさのうみ", "キラ", "かぜのおと"]
    mix = [(1, 3, "あさのうみ"), (5, 6, "きら"), (8, 10, "かぜのおと")]
    stem = [mix[0], (5.2, 6, "キラ"), mix[2]]

    def test_preserves_display_and_mix_onset(self):
        result = paired_kana_timing(self.lines, self.mix, self.stem, 12)
        self.assertIn("[00:05.000]キラ", result)

    def test_requires_unambiguous_corroboration(self):
        for middle in ([], [(6, 7, "きら")], [(5, 6, "きみ")],
                       [(5, 6, "きら"), (6, 7, "キラ")]):
            with self.subTest(middle=middle):
                stem = [self.mix[0], *middle, self.mix[2]]
                self.assertIsNone(paired_kana_timing(self.lines, self.mix, stem, 12))
