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
