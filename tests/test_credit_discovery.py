import unittest
from unittest.mock import call, patch

import lookup
import utaten


class CreditDiscoveryTests(unittest.TestCase):
    def test_quoted_duet_keeps_both_singers_and_version(self):
        caption = "Mist✕Q-風「夜道」Official Music Video"
        row = dict(trackName="夜道", artistName="Mist × Q-風", duration=88,
                   plainLyrics="街灯が水に踊る")
        with patch.object(lookup, "get_json", side_effect=[[], [
                dict(row, artistName="Mist"), dict(row, trackName="夜道 Live"), row]]) as search:
            self.assertEqual(lookup.caption_lyric_candidates(caption, None, 88), [row])
            self.assertEqual([c.kwargs for c in search.call_args_list], [
                dict(track_name="夜道", artist_name="Mist✕Q-風"), dict(track_name="夜道")])

    def test_localized_singer_remains_provisional_and_budget_is_shared(self):
        page = ('<h2 class="newLyricTitle__main">Daybreak</h2>'
                '<a href="/artist/42/"><span itemprop="name">朝霧</span></a>'
                '<div class="hiragana">窓に朝が咲く<br>白い帆を開く</div>')
        with (patch.object(utaten, "search_lyric_pages",
                           side_effect=[["a"], list("abcdef")]) as search,
              patch.object(utaten, "fetch", side_effect=[page.replace("Daybreak", "Fog")]
                           + [page] * 4) as fetch):
            rows = list(utaten.vocal_lyric_pages("Daybreak", "Morning Mist", allow_romaji=True))
        self.assertEqual(search.call_args_list, [call("Daybreak", "Morning Mist"), call("Daybreak", None)])
        self.assertEqual(fetch.call_count, 5)
        self.assertEqual(rows[1][1:], ("朝霧", "b"))
        self.assertNotIsInstance(rows[1][0], utaten.ConfirmedLyrics)

    def test_duet_catalog_query_checks_full_credit_after_title_search(self):
        from urllib.parse import parse_qs, urlsplit
        row = ('<tr><td><a href="/artist/43/">Pine &amp; 雪</a></td>'
               '<td><a href="/lyric/ab123/">朝の庭</a></td></tr>')
        solo = row.replace(" &amp; 雪", "").replace("ab123", "ab124")
        with patch.object(utaten, "fetch", return_value=solo + row) as fetch:
            pages = utaten.catalog_lyric_pages("朝の庭", "Pine✕雪")
        self.assertEqual(pages, ["https://utaten.com/lyric/ab123/"])
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0]).query), {"title": ["朝の庭"]})

    def test_localized_title_search_survives_empty_or_full_first_listing(self):
        page = ('<h2 class="newLyricTitle__main">Moonlit</h2>'
                '<a href="/artist/51/"><span itemprop="name">月野</span></a>'
                '<div class="hiragana">星を拾って<br>窓に並べる</div>')
        for first in ([], list("abcde")):
            with (patch.object(utaten, "search_lyric_pages", side_effect=[first, ["z"]]) as search,
                  patch.object(utaten, "fetch", side_effect=lambda link: page if link == "z" else "") as fetch):
                rows = list(utaten.vocal_lyric_pages("Moonlit", "Moon Field", allow_romaji=True))
            self.assertEqual(search.call_args, call("Moonlit", None))
            self.assertEqual(fetch.call_count, 5 if first else 1)
            self.assertEqual(rows[0][1:], ("月野", "z"))
            self.assertNotIsInstance(rows[0][0], utaten.ConfirmedLyrics)

    def test_duet_catalog_separators_preserve_order_and_members(self):
        caption = "Rain✕山川「風車」Official Music Video"
        row = dict(trackName="風車", artistName="Rain & 山川", duration=80,
                   plainLyrics="小さな風を集めよう")
        others = [dict(row, artistName=name) for name in
                  ("山川, Rain", "Rain", "Rain & 山川 & 木", "Rain山川")]
        with patch.object(lookup, "get_json", side_effect=[[], others + [row]]):
            self.assertEqual(lookup.caption_lyric_candidates(caption, "Rain × 山川", 80), [row])
