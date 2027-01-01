import unittest

from lookup import video_credit_candidates


class CatalogCaptionTests(unittest.TestCase):
    def test_promotional_text_is_outside_credits(self):
        for caption in (
            "Cloud - 星の橋【OFFICIAL MUSIC VIDEO】",
            "Cloud / 星の橋 - MUSIC VIDEO",
            "Cloud / 星の橋 -Special Lyric Video-",
            "Cloud – 星の橋 (Official Music Video) [TVアニメ『町』エンディング主題歌]",
            "#Cloud - 星の橋 [Official Video] #Moon",
            "Cloud 『「星の橋」（テレビアニメ「町」オープニングテーマ）』",
            "Cloud「星の橋（ＴＶアニメ「町」OPテーマ）」Music Video(2Chorus)",
            "アニメ「町」× Cloud「星の橋」コラボレーションMusic Video",
            "アニメ『町』ノンクレジットエンディング映像【Cloud「星の橋」】",
            "【町】Cloud MV『星の橋』(TV anime Moon Opening Theme)",
            "星の橋／Cloud",
            "星の橋/Cloud (TVアニメ『町』第２期オープニングテーマ)",
        ):
            with self.subTest(caption=caption):
                self.assertIn(("星の橋", "Cloud"), video_credit_candidates(caption))

    def test_preserve_versions_and_credit_filter(self):
        self.assertIn(("Rain", "雲野"), video_credit_candidates("雲野 (Kumo No) - Rain [Official Music Video]"))
        self.assertIn(("Music Video", "Cloud"), video_credit_candidates("Cloud - Music Video"))
        self.assertEqual(video_credit_candidates("Cloud - Dawn (Live) [Official Video]", "Cloud"),
                         [("Dawn (Live)", "Cloud")])
        self.assertEqual(video_credit_candidates("Cloud - Dawn [Official Video]", "Mist"), [])
        self.assertEqual(video_credit_candidates("Cloud「Rain / Sun」MV", "Cloud"),
                         [("Rain / Sun", "Cloud")])
        self.assertEqual(video_credit_candidates("A/B"), [])
