import json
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
    @patch("batch.whisper_model", return_value=None)
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates")
    @patch("batch.save_json")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_localized_match(self, exists, save, search, song, model, run, args):
        run.return_value.stdout = json.dumps(dict(id="source", track="湖", channel="雲 - Topic"))
        lrc = "[00:01.00]青い小舟を描く\n[00:05.00]朝の波に浮かべる"
        search.side_effect = [[], [dict(id=1, duration=90, syncedLyrics=lrc, artistName="雲")]]
        result = batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
        self.assertIn("youtube:lang=ja", run.call_args.args[0])
        search.assert_called_with("湖", "雲")
        self.assertEqual(result[:2], ("湖", "雲"))
        save.assert_called_once_with(Path("fixture/source.lrc"), lrc)

    @patch("batch.whisper_model", return_value=None)
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates", return_value=[])
    @patch("batch.music_video_credits")
    @patch("pathlib.Path.is_file", return_value=True)
    @patch("pathlib.Path.read_text", return_value="[00:01.00]Moon above the lake")
    def test_cached_repeat(self, read, exists, credits, search, song, model):
        for _ in range(2):
            result = batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
            self.assertEqual(result[2], Path("fixture/source.lrc"))
        credits.assert_not_called()

    @patch("batch.whisper_model", return_value="model")
    @patch("batch.lookup_song", return_value=(
        dict(title="Lake", artist="Cloud", channel="Cloud - Topic"), None))
    @patch("batch.lyric_candidates")
    @patch("batch.music_video_credits", return_value=("Lake", None))
    @patch("batch.save_json")
    @patch("batch.split_track", return_value=Path("fixture/backing.flac"))
    @patch("batch.retime_lyrics")
    @patch("pathlib.Path.is_file", return_value=False)
    def test_title_only_requires_vocal_match(self, exists, verify, split, save, credits, search, song, model):
        lrc = "[00:01.00]Silver shore"
        search.side_effect = [[], [dict(id=2, duration=90, syncedLyrics=lrc, artistName="雲 × 空")]]
        verify.return_value = (lrc, "verified")
        batch.timed_lyrics("source", None, 90, None, {}, Path("fixture"))
        search.assert_called_with("Lake", "")
        verify.assert_called_once()
        save.assert_called_once_with(Path("fixture/source.lrc"), lrc)
        save.reset_mock()
        with self.assertRaises(batch.LyricsNeeded):
            batch.matched_lyrics([dict(id=2, duration=90, syncedLyrics=lrc)], "Cloud",
                                 90, None, Path("fixture/source.lrc"),
                                 lambda _: (None, "mismatch"), verify_artist=True)
        save.assert_not_called()
