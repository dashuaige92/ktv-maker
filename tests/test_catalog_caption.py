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

    def test_collaboration_search_reuses_promotion_query_for_exact_credit(self):
        from unittest.mock import patch
        from lookup import caption_lyric_candidates

        caption = "アニメ「風の庭」× Meadow「Paper Sky」コラボレーションMusic Video"
        self.assertEqual(video_credit_candidates(caption), [("Paper Sky", "Meadow")])
        row = dict(trackName="Paper Sky", artistName="Meadow", duration=95,
                   plainLyrics="We fold the clouds into little wings")
        results = [dict(row, artistName="Hill"), dict(row, trackName="Paper Sky Live"), row]
        with patch("lookup.get_json", side_effect=[[dict(row, plainLyrics=None)], results]) as search:
            self.assertEqual(caption_lyric_candidates(caption, None, 95), [row])
            self.assertEqual([call.kwargs for call in search.call_args_list],
                             [dict(track_name="Paper Sky", artist_name="Meadow"),
                              dict(track_name="Paper Sky")])
        with patch("lookup.get_json", return_value=[row]) as search:
            self.assertEqual(caption_lyric_candidates(caption, "Hill", 95), [])
            self.assertEqual(caption_lyric_candidates(caption, None, 95), [row])
            search.assert_called_once()

    def test_theme_search_recovers_only_exact_credits_after_combined_miss(self):
        from unittest.mock import patch
        from lookup import caption_lyric_candidates

        row = dict(trackName="遠い港", artistName="風船", duration=91,
                   plainLyrics="紙の船を窓に浮かべる")
        results = [dict(row, artistName="砂"), dict(row, trackName="遠い港 Live"), row]
        for caption, miss in (
            ("アニメ『森の灯』ノンクレジットエンディング映像【風船「遠い港」】", []),
            ("風船　『「遠い港」（テレビアニメ「森の灯」オープニングテーマ）』",
             [dict(row, plainLyrics=None)]),
        ):
            with self.subTest(caption=caption), patch("lookup.get_json", side_effect=[miss, results]) as search:
                self.assertEqual(caption_lyric_candidates(caption, "砂", 90), [])
                self.assertEqual(caption_lyric_candidates(caption, None, 90), [row])
                self.assertEqual([call.kwargs for call in search.call_args_list],
                                 [dict(track_name="遠い港", artist_name="風船"),
                                  dict(track_name="遠い港")])
