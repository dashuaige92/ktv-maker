import unittest
from unittest.mock import patch

from lyric_timing import transcribe_lines


class ResponseAlignment(unittest.TestCase):
    def align(self, response, offset=0, missing=False):
        lines = [f"Drift {response} away", "Clouds gather"]
        mix = [(1, 2, "Drift"), (2, 3, "oh"), (3, 4, "away"),
               (6, 7, "Clouds"), (7, 8, "gather")]
        stem = [(1 + offset, 3, "Drift"), *mix[2:]]
        if missing:
            stem.pop()
        with patch("lyric_timing.transcript", return_value=stem), \
                patch("lyric_timing.match_lines", return_value=None), \
                patch("lyric_timing.complementary_matches", return_value=None):
            return transcribe_lines(lines, None, 10, None, None, attempts=[mix])

    def test_preserves_response_when_only_mix_hears_it(self):
        for response in ("(echo)", "（echo）"):
            result = self.align(response)
            self.assertIn(f"Drift {response} away", result)
            self.assertIn("Clouds gather", result)

    def test_track_disagreement(self):
        self.assertIsNone(self.align("(echo)", offset=1))

    def test_incomplete_stem(self):
        self.assertIsNone(self.align("(echo)", missing=True))

    def test_full_response_in_mix_only(self):
        for lead, response, tail in [("Silver", "call again", "river"),
                                     ("きらり", "もういちど", "ひかる")]:
            lines = [f"{lead} ({response}) {tail}", "Clouds gather", "Oh"]
            mix = [(1, 2, lead), (2, 4, response), (4, 5, tail), (6, 7, lines[1]), (8, 9, lines[2])]
            for onset, expected in [(1.2, True), (1.9, False)]:
                stem = [(onset, 5, lead + tail), *mix[-2:]]
                with patch("lyric_timing.transcript", return_value=stem), \
                        patch("lyric_timing.match_lines", return_value=None), \
                        patch("lyric_timing.complementary_matches", return_value=None):
                    result = transcribe_lines(lines, None, 10, None, None, attempts=[mix])
                if expected:
                    self.assertIn("[00:01.200]" + lines[0], result)
                else:
                    self.assertIsNone(result)
