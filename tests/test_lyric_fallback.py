from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import batch
import lyric_timing


class LyricFallbackTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.job = Path(directory.name)
        self.override = dict(title="Lake", artist="Cloud")
        self.plain = ["Row to the island", "Follow the moon", "Come home soon"]
        self.timed = "[00:01.00]Row to the island\n[00:05.00]Follow the moon"
        entry = dict(id=1, duration=90, plainLyrics="\n".join(self.plain))
        self.entries = [entry, entry.copy()]
        self.mock("lyric_candidates", self.entries)
        self.model = self.mock("whisper_model", "model")
        self.split = self.mock("split_track", self.job / "backing.flac")
        self.utaten = self.mock("lyric_lines", (["The lake is still"], "Cloud", "fixture"))
        self.transcribe = self.mock("transcribe_lines", None)
        self.subtitles = self.mock("subtitle_lyrics", self.job / "subtitle-draft.lrc")

    def mock(self, name, result):
        patcher = patch.object(batch, name, return_value=result)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def lookup(self):
        return batch.timed_lyrics("fixture", None, 90, SimpleNamespace(nextfire=None),
                                  self.override, self.job)

    def test_timed_then_cached(self):
        self.entries[0]["syncedLyrics"] = self.timed
        self.assertEqual(self.lookup()[2], self.job / "source.lrc")
        self.entries.clear()
        self.assertEqual(self.lookup()[2], self.job / "source.lrc")
        self.utaten.assert_not_called()
        self.split.assert_not_called()
        self.subtitles.assert_not_called()

    def test_utaten_stops_before_plain(self):
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.transcribe.assert_called_once()
        self.assertEqual(self.transcribe.call_args.args[0], ["The lake is still"])
        self.subtitles.assert_not_called()

    def test_plain_after_rejected_utaten_reuses_split(self):
        self.transcribe.side_effect = [None, self.timed]
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual([call.args[0] for call in self.transcribe.call_args_list],
                         [["The lake is still"], self.plain])
        self.split.assert_called_once()
        self.subtitles.assert_not_called()

    def test_duplicate_plain_attempted_once_before_subtitles(self):
        self.assertEqual(self.lookup()[2], self.subtitles.return_value)
        self.assertEqual(self.transcribe.call_count, 2)
        self.subtitles.assert_called_once()

    def test_no_model_or_subtitles(self):
        self.model.return_value = self.subtitles.return_value = None
        with patch("builtins.print") as output, self.assertRaises(batch.LyricsNeeded):
            self.lookup()
        output.assert_any_call("KTV_LYRICS fixture no-timing", flush=True)
        output.assert_any_call("KTV_LYRICS fixture no-model", flush=True)
        self.utaten.assert_not_called()
        self.split.assert_not_called()
        self.subtitles.assert_called_once()

    def test_supplied_untimed_lrc_uses_whisper_first(self):
        source = self.job / "input.lrc"
        source.write_text("[ti:Lake]\n" + "\n".join(self.plain), encoding="utf-8")
        self.override["lyrics"] = source
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        words = [(start, start + 2, line) for start, line in zip((1, 5, 9), self.plain)]
        with patch("lyric_timing.transcript", return_value=words) as whisper:
            draft = self.lookup()[2]
        whisper.assert_called_once_with(self.job / "lead-vocal.flac", "model", self.job, False)
        self.assertEqual(len(batch.parse_lrc(draft.read_text(encoding="utf-8"))), 3)
        self.utaten.assert_not_called()
        self.subtitles.assert_not_called()
