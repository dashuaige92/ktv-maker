import unittest
from unittest.mock import patch
import batch
import utaten


class Reference(unittest.TestCase):
    def test_guest_credits(self):
        self.assertTrue(utaten.same_title("空 feat. 雲", "空"))
        self.assertFalse(utaten.same_title("空 (Live)", "空"))
        self.assertFalse(utaten.same_title("空 feat. 雲", "空 feat. 月"))

    @patch("batch.vocal_lyric_pages")
    def test_localized_credit(self, find):
        entry = dict(artistName="雲", trackName="Sky", duration=120)
        find.side_effect = [[], [(["空へ"], "雲", "example")]]
        self.assertEqual(list(batch.reference_lines("Sky", "Cloud", "", [entry, entry], 120))[0][1], "雲")
        find.assert_called_with("Sky", "雲")

    @patch("batch.vocal_lyric_pages", return_value=[])
    def test_reject_ambiguous_or_different_version(self, find):
        entry = dict(artistName="雲", trackName="Sky", duration=120)
        for choices in ([entry, dict(entry,artistName="Moon")], [dict(entry,duration=88)]):
            list(batch.reference_lines("Sky", "Cloud", "", choices, 120))
            find.assert_called_once()
            find.reset_mock()

    def test_japanese_heading_retains_english_subtitle(self):
        self.assertTrue(utaten.romanized_title_matches("そら ～Blue Sky～", "Sora - Blue Sky -"))
        self.assertFalse(utaten.romanized_title_matches("そら ～Live～", "Sora - Blue Sky -"))
