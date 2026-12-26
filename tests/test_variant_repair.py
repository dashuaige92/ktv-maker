import unittest
from unittest.mock import patch

from lookup import video_lyric_titles
from lyric_timing import transcribe_lines


class VariantRepair(unittest.TestCase):
    def test_vocal_version_keeps_artist_filter(self):
        for tag in ("Acapella", "A Cappella Version", "A-Capella"):
            self.assertEqual(video_lyric_titles(f"Glass Bay ({tag})", "Reed", ""),
                             (["Glass Bay"], False))
        self.assertEqual(video_lyric_titles("Acapella Road", "Reed", ""), ([], False))

    def test_japanese_complementary_lines_require_agreement(self):
        lines = ["あおいそら", "ゆれるふね", "しろいつき", "ひかるうみ"]
        row = [(1, 2, 1, 0), (4, 5, 1, 0), (7, 8, 1, 0), (10, 11, 1, 0)]
        for shift in (0, 2):
            mix = [row[0], None, *row[2:]]
            stem = [(1 + shift, 2 + shift, 1, 0), row[1], None, row[3]]
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[[], []]), patch(
                    "lyric_timing.word_anchors", side_effect=[(r, .75) for r in (mix, stem, mix, stem)]):
                self.assertIsNone(transcribe_lines(lines, "mix", 15, None, None, attempts=attempts))
                result = transcribe_lines(lines, "stem", 15, None, None, attempts=attempts)
                if shift:
                    self.assertIsNone(result)
                else:
                    self.assertIn("[00:04.000]" + lines[1], result)

    def test_lrc_mix_and_stem_share_evidence(self):
        import batch
        from pathlib import Path
        lines = ["Glass lantern", "Copper boats", "Winter skies", "Quiet roads", "Morning sails"]
        words = [(3*i+1, 3*i+2, line) for i, line in enumerate(lines)]
        entry = dict(plainLyrics="\n".join(lines))
        with (patch("batch.whisper_model", return_value="model"),
              patch("batch.recording_candidates", return_value=("Lake", "Reed", [entry], [], False)),
              patch("batch.published_references", return_value=[]),
              patch("batch.full_vocal_track", return_value="stem"),
              patch("batch.subtitle_lyrics", return_value=None),
              patch("pathlib.Path.is_file", return_value=False),
              patch("batch.save_json") as save,
              patch("lyric_timing.transcript", side_effect=[words[:1]+words[2:], words[:3]+words[4:]])):
            batch.timed_lyrics("fixture", "mix", 20, None,
                               dict(title="Lake", artist="Reed"), Path("fixture"))
            self.assertIn("[00:04.000]Copper boats", save.call_args.args[1])
