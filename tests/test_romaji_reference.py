import json
import sys
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import Mock, patch

import utaten


def page(title, artist="Cloud"):
    return (f'<h2 class="newLyricTitle__main">{title}<span>'
            f'<a href="/artist/12/"><span itemprop="name">{artist}</span>'
            '<div class="hiragana">風を集めて<br>青い舟に乗る</div>')


class RomanizedReferenceTests(unittest.TestCase):
    def test_google_results_only_supply_validated_utaten_pages(self):
        wrong = "https://utaten.com/lyric/ja1/"
        right = "https://utaten.com/lyric/ja2/"
        listing = {"organic_results": [
            {"link": "https://example.com/lyric/ja5/"},
            {"link": wrong}, {"link": right}, {"link": right.rstrip("/")},
        ]}
        with patch.dict("os.environ", KTV_SERPAPI_KEY="fixture"), patch.object(
                utaten, "fetch", side_effect=[json.dumps(listing), page("Other"), page("Blue Boat")]) as fetch:
            self.assertEqual(utaten.lyric_lines("Blue Boat", "Cloud")[2], right)
        google, *pages = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(urlsplit(google).hostname, "serpapi.com")
        self.assertEqual(parse_qs(urlsplit(google).query)["q"], ["utaten Blue Boat Cloud"])
        self.assertEqual(pages, [wrong, right])

    def test_utaten_artist_results_require_both_credits_before_opening_page(self):
        listing = ''.join(
            f'<tr><td><a href="/lyric/ja{number}/">{title}</a></td>'
            f'<td><a href="/artist/12/">{artist}</a></td></tr>'
            for number, title, artist in ((1, "Blue Boat", "Mist"), (2, "Blue Boat Live", "Cloud"),
                                          (3, "Blue Boat", "Cloud")))
        with patch.object(utaten, "fetch", side_effect=[listing, page("Blue Boat")]) as fetch:
            result, = utaten.vocal_lyric_pages("Blue Boat", "Cloud", catalog_first=True)
        self.assertIsInstance(result[0], utaten.ConfirmedLyrics)
        self.assertEqual(result[2], "https://utaten.com/lyric/ja3/")
        self.assertEqual(parse_qs(urlsplit(fetch.call_args_list[0].args[0]).query), {"artist_name": ["Cloud"], "title": ["Blue Boat"]})

    def test_google_error_uses_yahoo_without_logging_the_key(self):
        url = "https://utaten.com/lyric/ja1/"
        with patch.dict("os.environ", KTV_SERPAPI_KEY="test-secret"), patch.object(
                utaten, "fetch", side_effect=[OSError("test-secret"), url]) as fetch, self.assertLogs() as logs:
            self.assertEqual(utaten.search_lyric_pages("Blue Boat", None), [url])
        self.assertEqual(urlsplit(fetch.call_args.args[0]).hostname, "search.yahoo.co.jp")
        self.assertNotIn("test-secret", str(logs.output))

    def test_primary_heading_preserves_subtitle_and_version(self):
        def primary(extra="", artist="Cloud"):
            return page("空 <span>Blue Sky</span>" + extra +
                        "<span>歌詞</span></h1>", artist).replace("<h2 ", "<h1 ")

        self.assertEqual(self.search(primary())[0], ["風を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(primary(" Live"))[0])
        self.assertFalse(self.search(primary(artist="Mist"))[0])
        self.assertFalse(self.search(primary(), primary())[0])

    def test_multiple_readings_in_one_ruby_keep_subtitle_and_version(self):
        ruby = "<ruby>蒼<rt>そ</rt>羅<rt>ら</rt></ruby>"
        heading = ruby + " ～Blue Sky～"
        good = page(heading).replace("風", ruby)
        self.assertEqual(self.search(good)[0], ["蒼羅を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])
        self.assertFalse(self.search(good, good)[0])
        self.assertFalse(self.search(page(heading.replace("</ruby>", "Live</ruby>")))[0])

    def test_native_ruby_and_break_attributes_keep_full_identity(self):
        ruby = ("<ruby lang='ja'><rb class='base'>天</rb><rp hidden>(</rp>"
                "<rt lang='ja'>そら</rt><rp hidden>)</rp></ruby>")
        heading = ruby + "<br class='mobile'/>～Blue Sky～"
        good = page(heading).replace("風", ruby).replace("<br>", "<br class='line'>")
        self.assertEqual(self.search(good)[0], ["天を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])
        self.assertFalse(self.search(good, good)[0])
        self.assertFalse(self.search(good, enabled=False)[0])

    def test_styled_lyric_container_preserves_identity_checks(self):
        def styled(version="", artist="Cloud", token="hiragana"):
            return page("空 ～Blue Sky～" + version, artist).replace(
                '<div class="hiragana">',
                f"<div lang='ja' class = 'body {token} active'>")

        self.assertEqual(self.search(styled())[0], ["風を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(styled(token="hiraganaAlt"))[0])
        self.assertFalse(self.search(styled(artist="Mist"))[0])
        self.assertFalse(self.search(styled(" Live"))[0])
        self.assertFalse(self.search(styled(), styled())[0])

    def test_styled_ruby_keeps_reading_and_removes_lyric_gloss(self):
        ruby = ("<span lang='ja' class='large ruby'>"
                "<span class = 'rb' lang='ja'>天</span>"
                "<span aria-hidden='true' class='rt small'>そら</span></span>")
        heading = ruby + " ～Blue Sky～"
        good = page(heading).replace("風", ruby)
        self.assertEqual(self.search(good)[0], ["天を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])
        self.assertFalse(self.search(good, good)[0])
        self.assertFalse(self.search(good, enabled=False)[0])

    def test_styled_artist_still_requires_matching_credit_and_version(self):
        def styled(artist="Cloud", version=""):
            return page("空 ～Blue Sky～" + version, artist).replace(
                '<a href="/artist/12/"><span itemprop="name">',
                "<a href='/artist/12'><span class='artist' itemprop = 'name' lang='ja'>")

        self.assertTrue(self.search(styled())[0])
        self.assertFalse(self.search(styled("Mist"))[0])
        self.assertFalse(self.search(styled(version=" Live"))[0])
        self.assertFalse(self.search(styled().replace("itemprop", "data-itemprop"))[0])

    def test_heading_attributes_keep_complete_recording_identity(self):
        def styled(extra="", artist="Cloud", token="newLyricTitle__main"):
            return page("空 ～Blue Sky～" + extra + "<span>歌詞</span></h2>", artist).replace(
                '<h2 class="newLyricTitle__main">',
                f"<h2 id='song' class='compact {token}' lang='ja'>")

        self.assertTrue(self.search(styled())[0])
        self.assertFalse(self.search(styled("<span>Live</span>"))[0])
        self.assertFalse(self.search(styled(artist="Mist"))[0])
        self.assertFalse(self.search(styled(token="newLyricTitle__mainAlt"))[0])
        self.assertFalse(self.search(styled(), styled())[0])

    def search(self, *pages, enabled=True):
        urls = [f"https://utaten.com/lyric/ab{i}/" for i in range(len(pages))]
        module = Mock()
        module.converter.return_value.convert.side_effect = lambda name: [
            {"hepburn": name.replace("空", "sora").replace("そら", "sora")}]
        with patch.dict(sys.modules, interleaved=module), patch.object(
                utaten, "fetch", side_effect=[" ".join(urls), *pages, "", ""]):
            return utaten.lyric_lines("Sora - Blue Sky -", "Cloud", allow_romaji=enabled)

    def test_paired_long_marks_frame_only_the_english_subtitle(self):
        self.assertTrue(self.search(page("空ーBlue Skyー"))[0])
        self.assertFalse(self.search(page("空ーBlue Skyー Live"))[0])
        self.assertFalse(self.search(page("空ーBlue Skyー", "Mist"))[0])
        self.assertFalse(self.search(page("空ーNight Skyー"))[0])
        self.assertEqual(utaten.title_dividers("スターーBlue Skyー"), "スター - Blue Sky -")

    def test_styled_subtitle_and_version_before_lyrics_label(self):
        def styled(extra="", artist="Cloud"):
            title = ('空<span class="subtitle"> ～Blue Sky～</span>'
                     + extra + "<span>歌詞</span></h2>")
            return page(title, artist)

        self.assertEqual(self.search(styled())[0], ["風を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(styled("<span>Live</span>"))[0])
        self.assertFalse(self.search(styled(artist="Mist"))[0])
        self.assertFalse(self.search(styled(), enabled=False)[0])
        self.assertFalse(self.search(styled(), styled())[0])

    def test_full_reading_and_credit_required(self):
        good = page("空 ～Blue Sky～")
        self.assertEqual(self.search(good)[0], ["風を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(good, enabled=False)[0])
        self.assertFalse(self.search(page("空 Blue Sky", "Mist"), page("空 Live"))[0])

    def test_ambiguous_readings_and_exact_precedence(self):
        pages = [page("空 Blue Sky"), page("そら Blue Sky")]
        self.assertFalse(self.search(*pages)[0])
        self.assertTrue(self.search(*pages, page("Sora Blue Sky"))[2].endswith("ab2/"))

    def test_subtitle_discovery_still_requires_full_heading(self):
        from urllib.parse import parse_qs, urlsplit

        def listing(url):
            query = parse_qs(urlsplit(url).query)["p"][0]
            self.assertEqual(query, "Blue Sky Cloud うたてん")
            return "https://utaten.com/lyric/ab1/ https://utaten.com/lyric/ab2/"

        module = Mock()
        module.converter.return_value.convert.return_value = [{"hepburn": "sora Blue Sky"}]
        with patch.dict(sys.modules, interleaved=module), patch.object(
                utaten, "fetch", side_effect=lambda url: (
                    listing(url) if "?" in url else
                    page("Blue Sky" if "ab1/" in url else "空 ～Blue Sky～"))):
            result = utaten.lyric_lines("Sora - Blue Sky -", "Cloud", allow_romaji=True)
        self.assertTrue(result[2].endswith("ab2/"))

    def test_contextual_heading_reading_keeps_version(self):
        ruby = ('<span class="ruby"><span class="rb">天</span>'
                '<span class="rt">そら</span></span>')
        good = page(ruby + " ～Blue Sky～")
        self.assertTrue(self.search(good)[0])
        self.assertFalse(self.search(good, enabled=False)[0])
        self.assertFalse(self.search(page(ruby + " ～Blue Sky～ Live"))[0])
        self.assertFalse(self.search(page(ruby + " Blue Sky", "Mist"))[0])
        self.assertFalse(self.search(good, page("空 Blue Sky"))[0])

    def test_kana_gloss_on_english_subtitle_preserves_spelling(self):
        def ruby(text, gloss):
            return (f'<span class="ruby"><span class="rb">{text}</span>'
                    f'<span class="rt">{gloss}</span></span>')

        heading = ruby("天", "そら") + " ～" + ruby("Blue Sky", "ブルースカイ") + "～"
        self.assertEqual(self.search(page(heading))[0], ["風を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading.replace("Blue", "Grey")))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])

    def test_heading_without_trailing_label(self):
        good = page("空 Blue Sky").replace("Sky<span>", "Sky</h2>")
        self.assertTrue(self.search(good)[0])

    def test_empty_romaji_search_tries_artist_with_same_identity_checks(self):
        from urllib.parse import parse_qs, urlsplit

        module = Mock()
        module.converter.return_value.convert.side_effect = lambda name: [
            {"hepburn": name.replace("空", "sora").replace("そら", "sora")}]
        urls = [f"https://utaten.com/lyric/xy{i}/" for i in range(6)]
        for last, accepted in [(page("雨"), True), (page("そら"), False)]:
            responses = ["", " ".join(urls), page("空", "Mist"), page("空 Live"),
                         page("空"), page("雪"), last]
            with patch.dict(sys.modules, interleaved=module), patch.object(
                    utaten, "fetch", side_effect=responses) as fetch:
                result = utaten.lyric_lines("Sora", "Cloud", allow_romaji=True)
            self.assertEqual(result[2], urls[2] if accepted else "")
            self.assertEqual(fetch.call_count, 7)
            queries = [parse_qs(urlsplit(c.args[0]).query)["p"][0]
                       for c in fetch.call_args_list[:2]]
            self.assertEqual(queries, ["Sora Cloud うたてん", "Cloud うたてん"])

    def test_empty_subtitle_search_retries_full_title(self):
        from urllib.parse import parse_qs, urlsplit

        title = "Sora - Blue Sky -"
        urls = [f"https://utaten.com/lyric/xy{i}/" for i in range(6)]
        for last, expected in [(title, urls[4]), ("Sora Live", "")]:
            responses = ["", " ".join(urls), page(title, "Mist"), page("Blue Sky"),
                         page("Sora"), page(title + " Live"), page(last)]
            with patch.object(utaten, "fetch", side_effect=responses) as fetch:
                result = utaten.lyric_lines(title, "Cloud", allow_romaji=True)
            self.assertEqual(result[2], expected)
            self.assertEqual(fetch.call_count, 7)
            queries = [parse_qs(urlsplit(c.args[0]).query)["p"][0]
                       for c in fetch.call_args_list[:2]]
            self.assertEqual(queries, ["Blue Sky Cloud うたてん", f"{title} Cloud うたてん"])

    def test_artist_search_after_both_title_queries_miss(self):
        from urllib.parse import parse_qs, urlsplit

        module = Mock()
        module.converter.return_value.convert.side_effect = lambda name: [
            {"hepburn": name.replace("空", "sora")}]
        urls = [f"https://utaten.com/lyric/cd{i}/" for i in range(6)]
        for last, expected in [("空 Blue Sky", urls[4]), ("空 Blue Sky Live", "")]:
            responses = ["", "", " ".join(urls), page("空"), page("Blue Sky"),
                         page("空 Blue Sky", "Mist"), page("空 Night Wind"), page(last)]
            with patch.dict(sys.modules, interleaved=module), patch.object(
                    utaten, "fetch", side_effect=responses) as fetch:
                result = utaten.lyric_lines("Sora - Blue Sky -", "Cloud", allow_romaji=True)
            self.assertEqual(result[2], expected)
            self.assertEqual(fetch.call_count, 8)
            self.assertEqual(parse_qs(urlsplit(fetch.call_args_list[2].args[0]).query)["p"],
                             ["Cloud うたてん"])

    def test_artist_search_is_opt_in(self):
        with patch.object(utaten, "fetch", return_value="") as fetch:
            self.assertFalse(utaten.lyric_lines("Sora", "Cloud")[0])
            fetch.assert_called_once()

    def test_unrelated_hits_leave_remaining_budget_for_artist(self):
        urls = [f"https://utaten.com/lyric/ef{i}/" for i in range(6)]
        title = "Sora - Blue Sky -"
        for final, expected in [(title, urls[4]), (title + " Live", "")]:
            responses = [urls[0], page(title, "Mist"),
                         urls[0].rstrip("/") + " " + urls[1], page("Blue Sky"),
                         " ".join(urls), page("Rain"), page("Snow"), page(final)]
            with patch.object(utaten, "fetch", side_effect=responses) as fetch:
                result = utaten.lyric_lines(title, "Cloud", allow_romaji=True)
            self.assertEqual(result[2], expected)
            pages = [c.args[0] for c in fetch.call_args_list if "?" not in c.args[0]]
            self.assertEqual(pages, urls[:5])

    def test_indented_ruby_preserves_title_version_and_lyric_text(self):
        ruby = ('<span class="ruby">\n  <span class="rb">天</span>\n'
                '  <span class="rt">そら</span>\n</span>')
        heading = ruby + " ～Blue Sky～"
        good = page(heading).replace("風", ruby)
        self.assertEqual(self.search(good)[0], ["天を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])
        self.assertFalse(self.search(good, enabled=False)[0])

    def test_layout_breaks_keep_complete_title_and_lyric_lines(self):
        ruby = ('<span class="ruby"><span class="rb">天</span>'
                '<span class="rt">そら</span></span>')
        for base in ("Sora", ruby):
            heading = base + "<br />～Blue<wbr>Sky～"
            with self.subTest(base=base):
                self.assertEqual(self.search(page(heading))[0], ["風を集めて", "青い舟に乗る"])
                self.assertFalse(self.search(page(heading + "<BR>Live"))[0])
                self.assertFalse(self.search(page(heading, "Mist"))[0])

    def test_multiple_readings_in_one_ruby_keep_subtitle_and_version(self):
        ruby = "<ruby>蒼<rt>そ</rt>羅<rt>ら</rt></ruby>"
        heading = ruby + " ～Blue Sky～"
        good = page(heading).replace("風", ruby)
        self.assertEqual(self.search(good)[0], ["蒼羅を集めて", "青い舟に乗る"])
        self.assertFalse(self.search(page(heading + " Live"))[0])
        self.assertFalse(self.search(page(heading, "Mist"))[0])
        self.assertFalse(self.search(good, good)[0])
        self.assertFalse(self.search(page(heading.replace("</ruby>", "Live</ruby>")))[0])

    def test_native_ruby_preserves_context_and_version(self):
        for ruby in ("<ruby>天<rt>そら</rt></ruby>",
                     "<ruby><rb>天</rb><rp>(</rp><rt>そら</rt><rp>)</rp></ruby>"):
            heading = ruby + " ～Blue Sky～"
            good = page(heading).replace("風", ruby)
            self.assertEqual(self.search(good)[0], ["天を集めて", "青い舟に乗る"])
            self.assertFalse(self.search(page(heading + " Live"))[0])
            self.assertFalse(self.search(page(heading, "Mist"))[0])
            self.assertFalse(self.search(good, good)[0])
            self.assertFalse(self.search(good, enabled=False)[0])

    def test_nested_redirects_share_budget_and_keep_identity_checks(self):
        from urllib.parse import quote
        urls = [f"https://utaten.com/lyric/zz{i}/" for i in range(6)]
        def redirect(url):
            return "https://search.example/?target=" + quote(quote(url, safe=""), safe="")

        listing = " ".join([urls[0], urls[0].rstrip("/"), redirect(
            urls[1].replace("//utaten", "//www.utaten")), *map(redirect, urls[2:])])
        title = "Reed - Silver Bay -"
        responses = [listing, page(title, "Mist"), page(title + " Live"),
                     page("Silver Bay"), page("Rain"), page(title)]
        with patch.object(utaten, "fetch", side_effect=responses) as fetch:
            result = utaten.lyric_lines(title, "Cloud", allow_romaji=True)
        self.assertEqual(result[2], urls[4])
        self.assertEqual([call.args[0] for call in fetch.call_args_list[1:]], urls[:5])

    def test_embedded_search_destinations_keep_page_validation(self):
        title = "Reed - Silver Bay -"
        listing = (r"https:\/\/utaten.com\/lyric\/ab10\/extra "
                   r"https:\/\/utaten.com\/lyric\/ab11\/ "
                   r"https:\u002F\u002Futaten.com\u002Flyric\u002Fab12\u002F "
                   "RU=https%3A%2F%2Futaten.com%2Flyric%2Fab13%2F/RK=2/RS=x")
        with patch.object(utaten, "fetch", side_effect=[
                listing, page(title, "Mist"), page(title + " Live"), page(title)]) as fetch:
            result = utaten.lyric_lines(title, "Cloud", allow_romaji=True)
        self.assertEqual(result[2], "https://utaten.com/lyric/ab13/")
        self.assertEqual([call.args[0] for call in fetch.call_args_list[1:]],
                         [f"https://utaten.com/lyric/ab{i}/" for i in (11, 12, 13)])

    def test_artist_reading_preserves_full_credit(self):
        for name in ('<ruby>Cloud<rt>くらうど</rt></ruby>',
                     '<span class="ruby"><span class="rb">Cloud</span>'
                     '<span class="rt">くらうど</span></span>'):
            with self.subTest(name=name):
                self.assertEqual(self.search(page("空 Blue Sky", name))[0],
                                 ["風を集めて", "青い舟に乗る"])
                self.assertFalse(self.search(page("空 Blue Sky", name + " Duo"))[0])
                self.assertFalse(self.search(page("空 Blue Sky Live", name))[0])

class CatalogMarkupTests(unittest.TestCase):
    def test_catalog_links_and_ruby_still_require_page_confirmation(self):
        listing = """<tr><td><a href='https://utaten.com/lyric/ja42/'><img></a>
            <a href='https://www.utaten.com/lyric/ja42/'>Blue Boat</a></td>
            <td><a href = '/artist/4/'><ruby>雲<rt>くも</rt></ruby></a></td></tr>"""
        with patch.object(utaten, "fetch", side_effect=[listing, page("Blue Boat", "雲")]):
            result, = utaten.vocal_lyric_pages("Blue Boat", "雲", catalog_first=True)
        self.assertIsInstance(result[0], utaten.ConfirmedLyrics)
        self.assertEqual(result[2], "https://utaten.com/lyric/ja42/")

    def test_catalog_rejects_foreign_links_and_preserves_limit(self):
        listing = "".join(
            f"<tr><td><a href='{host}/lyric/ja{i}/'>Lake</a></td>"
            "<td><a href='/artist/42/'>Cloud</a></td></tr>"
            for i, host in enumerate(["https://example.org"] + [""] * 7))
        with patch.object(utaten, "fetch", return_value=listing):
            self.assertEqual(utaten.catalog_lyric_pages("Lake", "Cloud"),
                             [f"https://utaten.com/lyric/ja{i}/" for i in range(1, 6)])

    def test_catalog_targets_song_beyond_first_artist_page(self):
        from urllib.parse import parse_qs, urlsplit
        from lookup import video_credit_candidates

        caption = "アニメ「月の港」× Cloud「Rain & Sun」コラボレーションMusic Video"
        pair, = video_credit_candidates(caption)

        def fetch(url):
            if url.endswith("/lyric/ja45/"):
                return page("Rain & Sun", "Cloud")
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query, {"artist_name": ["Cloud"], "title": ["Rain & Sun"]})
            return """<tr><td><a href="/lyric/ja45/">Rain &amp; Sun</a></td>
                      <td><a href="/artist/4/">Cloud</a></td></tr>"""

        with patch.object(utaten, "fetch", side_effect=fetch) as request:
            result, = utaten.vocal_lyric_pages(*pair, catalog_first=True)
        self.assertIsInstance(result[0], utaten.ConfirmedLyrics)
        self.assertEqual(request.call_count, 2)
