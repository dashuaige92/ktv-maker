import json
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest.mock import patch

import batch
import lookup


class TopicTests(unittest.TestCase):
    @patch("lookup.yt_dlp_args", return_value=[])
    @patch("lookup.subprocess.run")
    def test_identity(self, run, args):
        run.return_value.stdout = json.dumps(dict(id="other", title="Lake", channel="雲 - Topic"))
        self.assertEqual(lookup.music_video_credits("url", "Lake", topic_id="source"), ("Lake", None))

    @patch("lookup.yt_dlp_args", return_value=[])
    @patch("lookup.subprocess.run")
    @patch("batch.whisper_model", return_value="model")
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates")
    @patch("batch.save_json")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_localized_match(self, exists, save, search, song, model, run, args):
        run.return_value.stdout = json.dumps(dict(id="source", track="湖", channel="雲 - Topic"))
        lrc = "[00:01.00]青い小舟を描く\n[00:05.00]朝の波に浮かべる"
        search.side_effect = [[], [dict(id=1, duration=90, syncedLyrics=lrc, artistName="雲")]]
        with patch("batch.vocal_lyric_pages", return_value=[]), patch("batch.transcribe_lines", return_value=lrc):
            result = batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
        self.assertIn("youtube:lang=ja", run.call_args.args[0])
        search.assert_called_with("湖", "雲")
        self.assertEqual(result[:2], ("湖", "雲"))
        save.assert_called_once_with(Path("fixture/transcription-draft.lrc"), lrc)

    @patch("batch.whisper_model", return_value=None)
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates", return_value=[])
    @patch("batch.music_video_credits", return_value=("Lake", None))
    @patch("pathlib.Path.is_file", return_value=True)
    @patch("pathlib.Path.read_text", return_value="[00:01.00]Moon above the lake")
    def test_cached_repeat(self, read, exists, credits, search, song, model):
        with patch("batch.subtitle_lyrics", return_value=None):
            for _ in range(2):
                with self.assertRaises(batch.LyricsNeeded):
                    batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
        self.assertEqual(credits.call_count, 2)

    @patch("batch.whisper_model", return_value="model")
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates")
    @patch("batch.music_video_credits", return_value=("Lake", None))
    @patch("batch.save_json")
    @patch("batch.split_track", return_value=Path("fixture/backing.flac"))
    @patch("batch.transcribe_lines")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_title_only_requires_vocal_match(self, exists, verify, split, save, credits, search, song, model):
        lrc = "[00:01.00]Silver shore"
        search.side_effect = [[], [dict(id=2, duration=90, syncedLyrics=lrc, artistName="雲 × 空")]]
        verify.return_value = lrc
        with patch("batch.vocal_lyric_pages", return_value=[]):
            batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
        search.assert_called_with("Lake", "")
        verify.assert_called_once()
        save.assert_called_once_with(Path("fixture/transcription-draft.lrc"), lrc)

    @patch("batch.whisper_model", return_value="model")
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake - Morning light -", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.music_video_credits", return_value=("湖", "雲"))
    @patch("batch.lyric_candidates")
    @patch("batch.split_track", return_value=Path("fixture/backing.flac"))
    @patch("batch.subtitle_lyrics", return_value=None)
    @patch("batch.vocal_lyric_pages")
    @patch("batch.transcribe_lines")
    @patch("batch.save_json")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_topic_aliases_need_vocals(self, exists, save, transcribe, lines, subtitles,
                                       split, search, credits, song, model):
        wrong = "[00:01.00]A boat of paper"
        search.side_effect = [[], [], [], [
            dict(id=3, duration=90, syncedLyrics=wrong, plainLyrics="A boat of paper")]]
        verse = ["朝の湖に", "小さな星を描く"]
        lines.side_effect = [[], [(verse, "雲", "fixture")]]
        transcribe.return_value = "[00:02.00]朝の湖に\n[00:06.00]小さな星を描く"
        job = Path("fixture")
        result = batch.timed_lyrics("source", None, 90, SimpleNamespace(nextfire=None), {}, job)
        search.assert_called_with("Lake", "Cloud")
        lines.assert_called_with("湖", "雲", allow_romaji=False)
        transcribe.assert_called_once_with(verse, None, 90, "model", job, None)
        subtitles.assert_not_called()
        self.assertEqual(result[:2], ("Lake - Morning light -", "Cloud"))
        save.assert_called_once_with(job / "transcription-draft.lrc", transcribe.return_value)

    @patch("batch.get_json")
    def test_subtitle_search_requires_unique_full_reading(self, fetch):
        import sys
        from unittest.mock import Mock

        module = Mock()
        module.converter.return_value.convert.side_effect = lambda name: [
            {"hepburn": name.replace("空", "sora").replace("そら", "sora")}]
        title = "Sora - Silver Dawn -"
        good = dict(trackName="空 ～Silver Dawn～", artistName="Cloud", duration=91,
                    plainLyrics="風の舟で朝を待つ")
        fetch.return_value = [dict(good, artistName="Rain"), dict(good, duration=94),
                              dict(good, trackName="空 Silver Dawn Live"), good]
        with patch.dict(sys.modules, interleaved=module):
            self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [good])
            fetch.assert_called_once_with("https://lrclib.net/api/search",
                                          track_name="Silver Dawn", artist_name="Cloud")
            fetch.return_value.append(dict(good, trackName="そら Silver Dawn"))
            self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [])
            fetch.side_effect = TimeoutError()
            self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [])

    @patch("batch.get_json")
    def test_artist_page_prefers_unique_complete_reading(self, fetch):
        title = "Sora - Silver Dawn -"
        full = dict(trackName="そら ～Silver Dawn～", artistName="Cloud", duration=90,
                    plainLyrics="朝の窓に星を描く")
        base = dict(full, trackName="そら")
        other = dict(full, trackName="ソラ Silver Dawn")
        fetch.side_effect = [[], [base, full], [], [base, full, other]]
        self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [full])
        self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [])

    @patch("batch.romanized_title_matches")
    @patch("batch.get_json")
    def test_artist_catalog_for_missing_subtitle(self, fetch, reading):
        reading.side_effect = lambda name, title: name in ("舟", "ふね") and title == "Fune"
        title = "Fune - Quiet River -"
        good = dict(trackName="舟", artistName="Reed", duration=89,
                    plainLyrics="夕暮れの岸に灯をともす")
        catalog = [dict(good, artistName="Other"), dict(good, duration=93),
                   dict(good, trackName="舟 Live"), good]
        fetch.side_effect = [[], catalog, [], catalog + [dict(good, trackName="ふね")],
                             [], [None] * 20 + [good]]
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [good])
        fetch.assert_called_with("https://lrclib.net/api/search", artist_name="Reed")
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [])
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [])


class LocalizedSubtitleTests(unittest.TestCase):
    @patch("batch.get_json")
    def test_latin_subtitle_separators_require_unique_recording(self, fetch):
        title = "Fune - Quiet Sky -"
        full = dict(trackName="Fune ～Quiet Sky～", artistName="Reed", duration=91,
                    plainLyrics="Evening sails across the bay")
        records = [dict(full, trackName="Quiet Sky"), dict(full, artistName="Mist"),
                   dict(full, duration=93), dict(full, trackName="Fune Quiet Sky Live"), full]
        fetch.return_value = records
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [full])
        records.append(dict(full, trackName="Fune (Quiet Sky)"))
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [])
        fetch.side_effect = [[], [dict(full, trackName="Fune"), full]]
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [full])

    @patch("batch.get_json")
    def test_localized_title_with_different_separators(self, fetch):
        title = "星舟 - Quiet Sky -"
        good = dict(trackName="星舟 ～Quiet Sky～", artistName="Reed", duration=91,
                    plainLyrics="夜の港に風が吹く")
        fetch.return_value = [dict(good, trackName="別曲 Quiet Sky"),
                              dict(good, trackName="星舟 Quiet Sky Live"),
                              dict(good, artistName="Other"), dict(good, duration=93), good]
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [good])
        fetch.assert_called_once_with("https://lrclib.net/api/search",
                                      artist_name="Reed", track_name="Quiet Sky")
        fetch.return_value.append(dict(good, trackName="星舟 (Quiet Sky)"))
        self.assertEqual(batch.subtitle_candidates(title, "Reed", 90), [])

    @patch("batch.get_json")
    def test_localized_artist_listing_prefers_full_title(self, fetch):
        base = dict(trackName="星舟", artistName="Reed", duration=90)
        full = dict(base, trackName="星舟【Quiet Sky】")
        fetch.side_effect = [[], [base, full]]
        self.assertEqual(batch.subtitle_candidates("星舟 - Quiet Sky -", "Reed", 90), [full])

    @patch("batch.whisper_model", return_value="model")
    @patch("batch.lookup_song", return_value=(
        dict(title="Fune - Quiet River -", artist="Reed", channel="Reed - Topic"), None))
    @patch("batch.music_video_credits", return_value=("Fune - Quiet River -", None))
    @patch("batch.lyric_candidates", return_value=[])
    @patch("batch.get_json", return_value=[
        dict(trackName="舟", artistName="Reed", duration=89)])
    @patch("batch.romanized_title_matches", side_effect=lambda name, title: title == "Fune")
    @patch("batch.split_track", return_value=Path("fixture/backing.flac"))
    @patch("batch.subtitle_lyrics", return_value=None)
    @patch("batch.vocal_lyric_pages")
    @patch("batch.transcribe_lines")
    @patch("batch.save_json")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_native_catalog_spelling_requires_vocals(self, exists, save, transcribe, lines,
                                                     subtitles, split, reading, fetch, search,
                                                     credits, song, model):
        verse = ["夜明けの舟を", "小さな川に浮かべよう"]
        lines.side_effect = lambda title, artist, *args, **kwargs: (
            [(verse, artist, "fixture")] if title == "舟" else [])
        job = Path("fixture")
        args = SimpleNamespace(nextfire=None)
        timed = "[00:01.00]夜明けの舟を\n[00:04.00]小さな川に浮かべよう"
        transcribe.side_effect = [None, None, timed]
        with (patch("batch.full_vocal_track", return_value=job / "full-vocal.flac"),
              self.assertRaises(batch.LyricsNeeded)):
            batch.timed_lyrics("source", None, 90, args, {}, job)
        save.assert_not_called()
        result = batch.timed_lyrics("source", None, 90, args, {}, job)
        self.assertEqual(result[:2], ("Fune - Quiet River -", "Reed"))
        transcribe.assert_called_with(verse, None, 90, "model", job, None)
        save.assert_called_once_with(job / "transcription-draft.lrc", timed)

class BilingualTitleTests(unittest.TestCase):
    @patch("batch.get_json")
    def test_bilingual_alias_keeps_timing_variants_and_requires_verification(self, fetch):
        title = "Sora - Silver Dawn -"
        native = "空 - Silver Dawn -"
        row = dict(trackName=f"{native} - {title}", artistName="Cloud", duration=90)
        fetch.return_value = [dict(row, id=1), dict(row, id=2, trackName=f"{title} - {native}")]
        metadata = dict(title=title, artist="Cloud", channel="Cloud - Topic")
        with patch("batch.lyric_candidates", return_value=[]), \
             patch("batch.music_video_credits", return_value=(title, None)), \
             patch("pathlib.Path.is_file", return_value=False):
            result = batch.recording_candidates("source", metadata, 90, {}, "model")
        self.assertEqual([entry["id"] for entry in result[2]], [1, 2])
        self.assertIn((native, "Cloud"), result[3])
        fetch.return_value.append(dict(row, trackName=f"星 - Silver Dawn - - {title}"))
        self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [])

    @patch("batch.get_json")
    def test_bilingual_rejects_partial_or_different_recordings(self, fetch):
        title = "Sora - Silver Dawn -"
        row = dict(trackName=f"空 - Silver Dawn - - {title}", artistName="Cloud", duration=90)
        for bad in [dict(row, artistName="Rain"), dict(row, duration=93),
                    dict(row, trackName=f"空 - Silver Dawn Live - - {title}"),
                    dict(row, trackName=row["trackName"] + " Live"),
                    dict(row, trackName="空 - Silver Dawn - - Other - Silver Dawn -")]:
            with self.subTest(bad=bad):
                fetch.return_value = [bad]
                self.assertEqual(batch.subtitle_candidates(title, "Cloud", 90), [])


class TopicCatalogHitTests(unittest.TestCase):
    def test_localized_search_with_existing_catalog_text(self):
        metadata = dict(title="Snowfall", artist="Winter Sky", channel="Winter Sky - Topic")
        row = dict(duration=80, plainLyrics="A paper lantern floats away")
        with patch("batch.lyric_candidates", return_value=[row]), patch("batch.music_video_credits") as credits:
            for override, model, expected in [({}, "model", True), ({"candidate": 1}, "model", False),
                                               ({}, None, False)]:
                result = batch.recording_candidates("source", metadata, 80, override, model)
                self.assertEqual(result[2], [row])
                self.assertEqual(result[-1], expected)
            credits.assert_not_called()
