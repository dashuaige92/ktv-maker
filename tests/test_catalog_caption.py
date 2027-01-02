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

    def test_caption_records_require_both_credits_and_share_limit(self):
        from unittest.mock import patch
        from lookup import caption_lyric_candidates

        def search(endpoint, track_name, artist_name):
            return [dict(trackName="Lake", artistName=credit, duration=seconds,
                         plainLyrics="Fold the paper boat")
                    for credit, seconds in (("Mist", 90), ("Cloud", 82), ("Cloud", 86),
                                            ("Cloud", 89), ("Cloud", 93))]

        with patch("lookup.get_json", side_effect=search):
            for caption in ("Lake／Cloud", "Cloud / Lake - MUSIC VIDEO",
                            "アニメ『町』ノンクレジット映像【Cloud「Lake」】",
                            "Cloud – Lake (Official Music Video) [TVアニメ『町』主題歌]",
                            "Cloud 『「Lake」（アニメ「町」テーマ）』",
                            "Cloud「Lake（ＴＶアニメ「町」OPテーマ）」Music Video(2Chorus)",
                            "アニメ「町」× Cloud「Lake」コラボレーションMusic Video"):
                with self.subTest(caption=caption):
                    rows = caption_lyric_candidates(caption, None, 90)
                    self.assertEqual([r["duration"] for r in rows], [89, 93, 86])
                    self.assertEqual(caption_lyric_candidates(caption, "Mist", 90), [])
