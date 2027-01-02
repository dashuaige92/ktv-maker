import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import batch
import interleaved
import furigana
import pykakasi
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

    def test_recover_changed_catalog_only_after_vocal_verification(self):
        self.override.clear()
        self.mock("lookup_song", (dict(title="Lake", artist="Cloud"), None))
        draft = self.job / "transcription-draft.lrc"
        draft.write_text(self.timed, encoding="utf-8")
        key = "a" * 64
        cache = self.job / f"verified-timing-{key}.json"
        cache.write_text(json.dumps(dict(lrc=self.timed, digest="bad")), encoding="utf-8")
        self.assertEqual(batch.checkpoint_reference(self.job), [])
        digest = hashlib.sha256((key + self.timed).encode()).hexdigest()
        cache.write_text(json.dumps(dict(lrc=self.timed, digest=digest)), encoding="utf-8")
        self.assertEqual(self.lookup()[2], self.subtitles.return_value)
        self.assertEqual(draft.read_text(encoding="utf-8"), self.timed)
        fresh = self.timed.replace("00:01", "00:02")
        self.transcribe.side_effect = lambda lines, track, *args, **kwargs: (
            fresh if lines == self.plain[:2] and track == self.stem else None)
        self.assertEqual(self.lookup()[2], draft)
        self.assertEqual(draft.read_text(encoding="utf-8"), fresh)
        self.assertEqual(batch.checkpoint_reference(self.job), [])

    def test_instrumental_version_needs_vocal_source_on_repeat(self):
        self.override.clear()
        metadata = dict(title="Lake", artist="Cloud", video_title="Lake (Instrumental)")
        self.mock("lookup_song", (metadata, None))
        cached = self.job / "source.lrc"
        cached.write_text(self.timed, encoding="utf-8")
        for _ in range(2):
            with self.assertRaises(batch.LyricsNeeded) as caught:
                self.lookup()
            self.assertIn("recording with vocals", caught.exception.public_reason)
        self.assertEqual(cached.read_text(encoding="utf-8"), self.timed)
        self.model.assert_not_called()
        self.full_vocals.assert_not_called()
        self.subtitles.assert_not_called()

    def test_instrumental_in_song_name_allows_verified_timing(self):
        self.override.clear()
        self.mock("lookup_song", (dict(title="Instrumental Weather", artist="Cloud",
                                       candidates=self.entries), None))
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[0], "Instrumental Weather")
        self.transcribe.assert_called_once()

    def test_cover_reference_is_aligned_to_submitted_audio_and_credited(self):
        title = '【Singer】”青い舟 / Blue Boat" 歌いました'
        self.override.clear()
        self.entries.clear()
        self.mock("lookup_song", (dict(title=title, artist=None, channel="Singer", fallback_title=True), None))
        self.utaten.side_effect = [
            [], [(self.plain, "Original Artist", "https://utaten.com/lyric/ja123/")],
        ]
        self.transcribe.return_value = self.timed
        attribution = {}
        result = batch.timed_lyrics("fixture", self.audio, 90, SimpleNamespace(nextfire=None),
                                    self.override, self.job, attribution=attribution)
        self.assertEqual(result[:2], ("青い舟", "Singer"))
        self.utaten.assert_called_with("青い舟", None)
        self.transcribe.assert_called_once_with(self.plain, self.audio,
                                                90, "model", self.job, None)
        self.assertEqual(attribution["cover_lyric_credit"], "Original Artist")
        self.subtitles.assert_not_called()

    def test_display_credits(self):
        clean = batch.display_credits
        self.assertEqual(clean("Cloud - Lake [Acoustic] (Official MV) #music", "Cloud"),
                         ("Lake [Acoustic]", "Cloud"))
        self.assertEqual(clean("雲「湖」MV", ""), ("湖", "雲"))
        self.assertEqual(clean("Lake | Cover by Sky", ""), ("Lake", "Sky"))
        self.assertEqual(clean("A - B [4K]", "", "A"), ("B", "A"))
        self.assertEqual(clean("A - B [4K]", ""), ("A - B", ""))
        self.assertEqual(clean("[captions] ‘Lake’ / Cloud / Label", "Cloud"),
                         ("Lake", "Cloud"))

    def test_structured_credits_require_a_confirmed_page_and_recording(self):
        self.override.clear()
        self.entries.clear()
        page = "https://utaten.com/lyric/ja123/"
        fixtures = (
            ('[任意] (extras) 「lake / moon」 / Cloud / Label', "Lake / Moon"),
            ('【字幕】Cloud『lake』', "Lake"),
            ('(any wording) “lake” | Cloud | Channel', "Lake"),
            ('[x] Cloud — Lake', "Lake"),
            ('Lake ［Live］ | Cloud', "Lake [Live]"),
        )
        for raw, song in fixtures:
            with self.subTest(raw=raw):
                self.mock("lookup_song", (dict(title=raw, artist=None, fallback_title=True), None))

                def search(title, artist, *_args, **_kwargs):
                    if title.casefold() == song.casefold() and artist == "Cloud":
                        yield self.plain, "Cloud", "unconfirmed"
                        yield utaten.ConfirmedLyrics(self.plain, song), "Cloud", page

                self.utaten.side_effect = search
                self.transcribe.reset_mock()
                self.transcribe.return_value = self.timed
                self.assertEqual(self.lookup()[:2], (song, "Cloud"))
                self.transcribe.assert_called_once_with(
                    self.plain, self.audio, 90, "model", self.job, None, attempts=[])
                self.transcribe.return_value = None
                with self.assertRaisesRegex(batch.LyricsNeeded, "Confirmed UtaTen"):
                    self.lookup()

    def test_caption_lrclib_credits_require_vocal_match(self):
        self.override.clear()
        self.entries.clear()
        self.utaten.return_value = []
        raw = "Cloud / Lake - MUSIC VIDEO"
        self.mock("lookup_song", (dict(title=raw, artist=None, fallback_title=True), None))
        row = dict(trackName="Lake", artistName="Cloud", plainLyrics="\n".join(self.plain))
        self.mock("caption_lyric_candidates", [row])
        self.transcribe.side_effect = [None, self.timed]
        self.assertEqual(self.lookup()[:2], ("Lake", "Cloud"))
        self.assertEqual([call.args[1] for call in self.transcribe.call_args_list],
                         [self.audio, self.stem])

    def test_caption_search_after_rejected_page_or_empty_catalog_record(self):
        self.override.clear()
        raw = "Cloud / Lake -Special Lyric Video-"
        self.mock("lookup_song", (dict(title=raw, artist=None, fallback_title=True), None))
        row = dict(trackName="Lake", artistName="Cloud", plainLyrics="\n".join(self.plain))
        search = self.mock("caption_lyric_candidates", [row])
        for rejected in (False, True):
            with self.subTest(rejected=rejected):
                self.entries[:] = [] if rejected else [dict(duration=90, plainLyrics=None)]
                self.utaten.return_value = [(["Drift past the pier"], "Mist", "")] if rejected else []
                self.transcribe.side_effect = [None, None, self.timed] if rejected else [self.timed]
                search.reset_mock()
                self.assertEqual(self.lookup()[:2], ("Lake", "Cloud"))
                search.assert_called_once_with(raw, None, 90)
                self.assertEqual(self.transcribe.call_args.args[0], self.plain)

    def test_unconfirmed_structured_credits_do_not_replace_source(self):
        raw = "[misc] Lake / Cloud / Label"
        self.override.clear()
        self.entries.clear()
        self.mock("lookup_song", (dict(title=raw, artist=None, fallback_title=True), None))
        self.utaten.return_value = [(self.plain, "Another Artist", "unconfirmed")]
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[:2], (raw, "Another Artist"))
        self.transcribe.assert_called_once()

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
        self.utaten.return_value = []
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.entries.clear()
        (self.job / "source.lrc").write_text(self.timed, encoding="utf-8")
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual(self.utaten.call_count, 2)
        self.assertEqual(self.transcribe.call_count, 2)
        self.split.assert_not_called()
        self.subtitles.assert_not_called()

    def test_utaten_stops_before_plain(self):
        self.transcribe.return_value = self.timed
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.transcribe.assert_called_once()
        self.assertEqual(self.transcribe.call_args.args[0], ["The lake is still"])
        self.subtitles.assert_not_called()

    def test_plain_after_rejected_utaten_uses_mix(self):
        self.transcribe.side_effect = [None, None, self.timed]
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual([call.args[0] for call in self.transcribe.call_args_list],
                         [["The lake is still"], ["The lake is still"], self.plain])
        self.split.assert_not_called()
        self.full_vocals.assert_called_once_with(self.audio)
        self.subtitles.assert_not_called()

    def test_japanese_page_pairs_tracks_before_duplicate_lrc(self):
        lines = ["あさひがのぼる", "きりをぬけて", "ふねはすすむ", "まどにうつる", "ほしのかけら"]
        self.utaten.return_value = [(lines, "Cloud", "fixture")]
        self.entries[:] = [dict(duration=90, plainLyrics="\n".join(lines))]
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        words = [(3*i + 1, 3*i + 2, line) for i, line in enumerate(lines)]
        mix = words[:1] + words[2:]
        stem = words[:3] + words[4:]
        with patch("lyric_timing.transcript", side_effect=[mix, stem] * 2):
            for _ in range(2):
                draft = self.lookup()[2].read_text(encoding="utf-8")
                self.assertIn("[00:04.000]" + lines[1], draft)
                self.assertIn("[00:10.000]" + lines[3], draft)
        self.subtitles.assert_not_called()

        # Even with a previous draft, conflicting clocks must fall through.
        shifted = [(a + 2, b + 2, line) for a, b, line in stem]
        with patch("lyric_timing.transcript", side_effect=[mix, shifted]):
            self.lookup()
        self.subtitles.assert_called_once()

    def test_rejected_page_advances_to_next_search_result(self):
        first = "https://utaten.com/lyric/ja123/"
        second = "https://utaten.com/lyric/ja456/"

        def page(heading, artist, lines):
            return (f'<h2 class="newLyricTitle__main">{heading}</h2>'
                    f'<a href="/artist/42/"><span itemprop="name">{artist}</span></a>'
                    '<div class="hiragana">' + "<br>".join(lines) + "</div>")

        pages = {first: page("Another Lake", "Cloud", ["Thunder breaks the silence", "Find a place to hide"]),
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

    def test_confirmed_page_requires_timing_review_even_with_cached_lrc(self):
        (self.job / "source.lrc").write_text(self.timed)
        page = ('<h2 class="newLyricTitle__main">Lake</h2>'
                '<a href="/artist/42/"><span itemprop="name">Cloud</span></a>'
                '<div class="hiragana"><ruby>空<rt>あお</rt></ruby>へ<br>月へ<br>海へ</div>')
        with (patch.object(batch, "vocal_lyric_pages", utaten.vocal_lyric_pages),
              patch.object(utaten, "search_lyric_pages", return_value=["other", "exact"]),
              patch.object(utaten, "fetch", side_effect=[page.replace("Lake", "Sea"), page])):
            with self.assertRaisesRegex(batch.LyricsNeeded, "timing review"):
                self.lookup()
        self.assertEqual([c.args[1] for c in self.transcribe.call_args_list], [self.audio, self.stem])
        for call in self.transcribe.call_args_list:
            self.assertEqual(call.args[0][0], "｜空《あお》へ")
        self.subtitles.assert_not_called()

    def test_duplicate_plain_attempted_once_before_subtitles(self):
        self.assertEqual(self.lookup()[2], self.subtitles.return_value)
        self.assertEqual([call.args[1] for call in self.transcribe.call_args_list],
                         [self.audio, self.stem, self.audio, self.stem])
        self.subtitles.assert_called_once()

    def test_full_vocals_retried_in_reference_order_after_mix_fails(self):
        self.transcribe.side_effect = [None, None, None, self.timed]
        self.assertEqual(self.lookup()[2], self.job / "transcription-draft.lrc")
        self.assertEqual([call.args[:2] for call in self.transcribe.call_args_list],
                         [(["The lake is still"], self.audio), (["The lake is still"], self.stem),
                          (self.plain, self.audio), (self.plain, self.stem)])
        self.full_vocals.assert_called_once_with(self.audio)
        self.split.assert_not_called()
        self.subtitles.assert_not_called()

    def test_subtitles_cannot_override_confirmed_lyrics_without_whisper(self):
        self.model.return_value = None
        self.utaten.return_value = [(utaten.ConfirmedLyrics(self.plain), "Cloud", "fixture")]
        with self.assertRaisesRegex(batch.LyricsNeeded, "timing review"):
            self.lookup()

    def test_no_model_or_subtitles(self):
        self.model.return_value = self.subtitles.return_value = None
        with patch("builtins.print") as output, self.assertRaises(batch.LyricsNeeded):
            self.lookup()
        output.assert_any_call("KTV_LYRICS fixture no-timing", flush=True)
        output.assert_any_call("KTV_LYRICS fixture no-model", flush=True)
        self.utaten.assert_not_called()
        self.split.assert_not_called()
        self.subtitles.assert_called_once()

    def test_supplied_untimed_lrc_uses_whisper_after_publisher_miss(self):
        source = self.job / "input.lrc"
        source.write_text("[ti:Lake]\n" + "\n".join(self.plain), encoding="utf-8")
        self.override["lyrics"] = source
        self.utaten.return_value = []
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        words = [(start, start + 2, line) for start, line in zip((1, 5, 9), self.plain)]
        with patch("lyric_timing.transcript", return_value=words) as whisper:
            draft = self.lookup()[2]
        whisper.assert_called_once_with(self.audio, "model", self.job, False)
        self.assertEqual(len(batch.parse_lrc(draft.read_text(encoding="utf-8"))), 3)
        self.utaten.assert_called_once()
        self.subtitles.assert_not_called()

    def test_alive_alia_publisher_and_recording_beat_all_lrc_paths(self):
        # Authored lines exercise the two reported counter positions and a nonliteral reading.
        self.override.update(title="AliVe", artist="AliA", refresh_ruby=False)
        wrong = "[00:01.00]2｜人《にん》でまちがい\n[00:04.00]1｜人《にん》でまちがい"
        self.entries[0]["syncedLyrics"] = wrong
        page = ('<div class="hiragana"><ruby>2人<rt>ふたり</rt></ruby>でうたう<br>'
                '<span class="ruby"><span class="rb">1人</span><span class="rt">ひとり</span></span>'
                'でえがく<br><ruby>宇宙<rt>そら</rt></ruby>にとどけ</div>')
        words = [(22.75, 25, "ふたりでうたう"), (61.81, 64, "ひとりでえがく"), (70, 72, "そらにとどけ")]
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        source = self.job / "source.lrc"
        with (patch.object(batch, "vocal_lyric_pages", utaten.vocal_lyric_pages),
              patch.object(utaten, "search_lyric_pages", return_value=["https://utaten.com/lyric/ja123/"]),
              patch.object(utaten, "fetch", return_value=page),
              patch("lyric_timing.transcript", return_value=words) as whisper):
            for mode in ("fresh", "cached", "provided"):
                if mode == "cached":
                    self.entries.clear()
                    source.write_text(wrong, encoding="utf-8")
                if mode == "provided":
                    self.override["lyrics"] = source
                result = self.lookup()[2].read_text(encoding="utf-8")
                (self.job / "verified-readings.lrc").write_text(wrong, encoding="utf-8")
                final = batch.verified_readings(result, self.job).read_text(encoding="utf-8")
                guide = ["".join(interleaved.romanize(cue)) for cue in batch.parse_lrc(final)]
                self.assertIn("futari", guide[0])
                self.assertIn("hitori", guide[1])
                self.assertIn("sora", guide[2])
                self.assertIn("[00:22.750]｜2人《ふたり》でうたう", final)
                self.assertIn("[01:01.810]｜1人《ひとり》でえがく", final)
                self.assertIn("｜宇宙《そら》", final)
                self.assertNotIn("にん", final)
            self.assertEqual(whisper.call_count, 3)
            self.assertEqual(source.read_text(encoding="utf-8"), wrong)

    def test_cached_ruby_removed_and_recording_resolves_nonliteral_reading(self):
        self.entries.clear()
        self.utaten.return_value = []
        self.transcribe.side_effect = lyric_timing.transcribe_lines
        source = self.job / "source.lrc"
        source.write_text("[00:01.00]きらめく｜宇宙《うちゅう》をみてる", encoding="utf-8")
        with patch("lyric_timing.transcript", return_value=[(5, 8, "きらめくそらをみてる")]):
            result = self.lookup()[2].read_text(encoding="utf-8")
        self.assertIn("[00:05.000]きらめく｜宇宙《そら》をみてる", result)
        with patch("lyric_timing.transcript", return_value=[]):
            self.assertEqual(self.lookup()[2], self.subtitles.return_value)

    def test_alive_counter_fallback_preserves_verified_ruby(self):
        result = furigana.annotate_lrc("[00:01.00]2人で１人と｜2人《ぼくら》", pykakasi.kakasi())
        self.assertEqual(result, "[00:01.00]｜2人《ふたり》で｜１人《ひとり》と｜2人《ぼくら》\n")

    def test_alive_split_transcript_and_kana_agree(self):
        for words in ([(1, 2, "2"), (2, 3, "人"), (3, 4, "で")], [(1, 4, "ふたりで")]):
            rows, coverage = lyric_timing.word_anchors(["2人で"], words, True)
            self.assertEqual(coverage, 1)
            self.assertEqual(rows[0][0], 1)

    def test_pinned_candidate_cannot_skip_vocals(self):
        self.override["candidate"] = 123
        self.utaten.return_value = []
        with patch("batch.get_json", return_value=dict(id=123, duration=90, syncedLyrics=self.timed)):
            self.assertEqual(self.lookup()[2], self.subtitles.return_value)
        self.assertEqual([call.args[1] for call in self.transcribe.call_args_list],
                         [self.audio, self.stem])
