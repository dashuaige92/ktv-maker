from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import batch
import lyric_timing
import utaten


class LyricFallbackTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.job = Path(directory.name)
        self.audio = self.job / "original.m4a"
        self.stem = self.job / "full-vocal.flac"
        self.full_vocals = self.mock("full_vocal_track", self.stem)
        self.override = dict(title="Lake", artist="Cloud")
        self.plain = ["Row to the island", "Follow the moon", "Come home soon"]
        self.timed = "[00:01.00]Row to the island\n[00:05.00]Follow the moon"
        entry = dict(id=1, duration=90, plainLyrics="\n".join(self.plain))
        self.entries = [entry, entry.copy()]
        self.mock("lyric_candidates", self.entries)
        self.model = self.mock("whisper_model", "model")
        self.split = self.mock("split_track", self.job / "backing.flac")
        self.utaten = self.mock("vocal_lyric_pages", [(["The lake is still"], "Cloud", "fixture")])
        self.transcribe = self.mock("transcribe_lines", None)
        self.subtitles = self.mock("subtitle_lyrics", self.job / "subtitle-draft.lrc")

    def mock(self, name, result):
        patcher = patch.object(batch, name, return_value=result)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def lookup(self):
        return batch.timed_lyrics("fixture", self.audio, 90, SimpleNamespace(nextfire=None),
                                  self.override, self.job)

    def test_cover_reference_is_aligned_to_submitted_audio_and_credited(self):
        title = '【Singer】”青い舟 / Blue Boat" 歌いました'
        self.override.clear()
        self.entries.clear()
        self.mock("lookup_song", (dict(title=title, artist=None, channel="Singer"), None))
        self.utaten.side_effect = [
            [], [(self.plain, "Original Artist", "https://utaten.com/lyric/ja123/")],
        ]
        self.transcribe.return_value = self.timed
        attribution = {}
        result = batch.timed_lyrics("fixture", self.audio, 90, SimpleNamespace(nextfire=None),
                                    self.override, self.job, attribution=attribution)
        self.assertEqual(result[:2], (title, ""))
        self.utaten.assert_called_with("青い舟", None)
        self.transcribe.assert_called_once_with(self.plain, self.audio,
                                                90, "model", self.job, None)
        self.assertEqual(attribution["cover_lyric_credit"], "Original Artist")
        self.subtitles.assert_not_called()

    def test_presentation_tag_is_removed_but_song_version_is_kept(self):
        title = "Lake [Acoustic] [Original MV]"
        self.override.clear()
        self.entries.clear()
        self.mock("lookup_song", (dict(title=title, artist="Cloud"), None))
        self.utaten.side_effect = [[], [(self.plain, "Cloud", "")]]
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[0], title)
        self.utaten.assert_called_with("Lake [Acoustic]", "Cloud")

    def test_failure_distinguishes_missing_and_unmatched_text(self):
        self.entries.clear()
        self.subtitles.return_value = None
        with self.assertRaises(batch.LyricsNeeded) as mismatch:
            self.lookup()
        self.assertIn("did not match", mismatch.exception.public_reason)
        self.utaten.return_value = []
        with self.assertRaises(batch.LyricsNeeded) as missing:
            self.lookup()
        self.assertIn("couldn't find published lyrics", missing.exception.public_reason)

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

    def test_plain_after_rejected_utaten_uses_mix(self):
        self.transcribe.side_effect = [None, self.timed]
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual([call.args[0] for call in self.transcribe.call_args_list],
                         [["The lake is still"], self.plain])
        self.split.assert_not_called()
        self.full_vocals.assert_not_called()
        self.subtitles.assert_not_called()

    def test_rejected_page_advances_to_next_search_result(self):
        first = "https://utaten.com/lyric/ja123/"
        second = "https://utaten.com/lyric/ja456/"

        def page(heading, artist, lines):
            return (f'<h2 class="newLyricTitle__main">{heading}</h2>'
                    f'<a href="/artist/42/"><span itemprop="name">{artist}</span></a>'
                    '<div class="hiragana">' + "<br>".join(lines) + "</div>")

        pages = {first: page("Lake", "Cloud", ["Thunder breaks the silence", "Find a place to hide"]),
                 second: page("Blue Lake", "Cloud Harbor", self.plain)}
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        words = [(start, start + 2, line) for start, line in zip((1, 5, 9), self.plain)]
        with (patch.object(batch, "vocal_lyric_pages", utaten.vocal_lyric_pages),
              patch.object(utaten, "search_lyric_pages", return_value=[first, second]),
              patch.object(utaten, "fetch", side_effect=pages.__getitem__) as fetch,
              patch("lyric_timing.transcript", return_value=words)):
            for _ in range(2):
                draft = self.lookup()[2]
                self.assertIn(self.plain[0], draft.read_text(encoding="utf-8"))
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [first, second] * 2)
        self.assertEqual(self.transcribe.call_count, 4)
        self.subtitles.assert_not_called()

    def test_duplicate_plain_attempted_once_before_subtitles(self):
        self.assertEqual(self.lookup()[2], self.subtitles.return_value)
        self.assertEqual([call.args[1] for call in self.transcribe.call_args_list],
                         [self.audio, self.audio, self.stem, self.stem])
        self.subtitles.assert_called_once()

    def test_full_vocals_retried_in_reference_order_after_mix_fails(self):
        self.transcribe.side_effect = [None, None, None, self.timed]
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual([call.args[:2] for call in self.transcribe.call_args_list],
                         [(["The lake is still"], self.audio), (self.plain, self.audio),
                          (["The lake is still"], self.stem), (self.plain, self.stem)])
        self.full_vocals.assert_called_once_with(self.audio)
        self.split.assert_not_called()
        self.subtitles.assert_not_called()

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
        whisper.assert_called_once_with(self.audio, "model", self.job, False)
        self.assertEqual(len(batch.parse_lrc(draft.read_text(encoding="utf-8"))), 3)
        self.utaten.assert_not_called()
        self.subtitles.assert_not_called()
