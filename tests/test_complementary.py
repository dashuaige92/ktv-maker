import unittest
from unittest.mock import patch

from lyric_timing import transcribe_lines


class ComplementaryTiming(unittest.TestCase):
    lines = ["Lanterns glow", "Copper bells", "Winter skies", "Quiet roads", "Morning sails"]

    def align(self, missing, shift=0):
        words = [(i * 3 + 1, i * 3 + 2, line) for i, line in enumerate(self.lines)]
        mix = words[:1] + words[2:]
        stem = [(a + shift, b + shift, line) for i, (a, b, line) in enumerate(words)
                if i != missing]
        attempts = []
        with patch("lyric_timing.transcript", side_effect=[mix, stem]) as read:
            self.assertIsNone(transcribe_lines(self.lines, "mix", 20, None, None, attempts=attempts))
            result = transcribe_lines(self.lines, "stem", 20, None, None, attempts=attempts)
            self.assertEqual(read.call_count, 2)
            return result

    def test_complementary_gaps(self):
        result = self.align(3)
        self.assertEqual([line.split("]")[-1] for line in result.splitlines()
                          if not line.endswith("]")], self.lines)
        self.assertIn("[00:04.000]Copper bells", result)

    def test_missing_or_disagreeing_evidence(self):
        self.assertIsNone(self.align(1))
        self.assertIsNone(self.align(3, 2))

    def test_whole_words_recover_unique_repeated_lines(self):
        lines = ["Amber", "Cedar", "River", "Amber"]
        tokens = ["cedarriverbank", "Amber", "oh", "Cedar", "oh", "River", "Amber"]
        words = [(2*i, 2*i+1, token) for i, token in enumerate(tokens)]
        attempts = []
        with patch("lyric_timing.transcript", side_effect=[words, words]):
            self.assertIsNone(transcribe_lines(lines, "mix", 20, None, None, attempts=attempts))
            result = transcribe_lines(lines, "stem", 20, None, None, attempts=attempts)
        self.assertIn("[00:02.000]Amber", result)
        self.assertIn("[00:12.000]Amber", result)

    def test_exact_fallback_rejects_ambiguous_or_partial_words(self):
        from lyric_timing import exact_line_timing
        lines = ["Amber", "Cedar", "River"]
        for tokens in (["Amber", "Cedar", "Cedar", "River"], ["Amber", "Cedarwood", "River"]):
            words = [(2*i, 2*i+1, token) for i, token in enumerate(tokens)]
            self.assertIsNone(exact_line_timing(lines, words, 20))

    def test_unique_whole_words_with_complementary_omissions(self):
        lines = ["Amber", "Cedar", "River", "Amber", "Willow", "Maple"]
        tokens = ["cedarriverbank", "Amber", "oh", "Cedar", "oh", "River",
                  "Amber", "Willow", "Maple"]
        def track(skip):
            return [(2*i, 2*i+1, token) for i, token in enumerate(tokens) if token != skip]

        for missing in ("Maple", "Willow"):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[track("Willow"), track(missing)]):
                self.assertIsNone(transcribe_lines(lines, "mix", 20, None, None, attempts=attempts))
                result = transcribe_lines(lines, "stem", 20, None, None, attempts=attempts)
            if missing == "Willow":
                self.assertIsNone(result)
            else:
                self.assertIn("[00:02.000]Amber", result)
                self.assertIn("[00:14.000]Willow", result)
                self.assertIn("[00:16.000]Maple", result)

    def test_insertions_require_unique_words_and_agreeing_tracks(self):
        lines = ["Amber", "Cedar river", "Amber"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river", "hey", "Amber"]

        def track(parts, shift=0):
            return [(shift+i*.5, shift+i*.5+.4, word) for i, word in enumerate(parts)]

        def align(stem):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[track(tokens), stem]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        self.assertIn("[00:01.500]Cedar river", align(track(tokens)))
        self.assertIsNone(align(track(tokens, 2)))

        from lyric_timing import token_anchors
        for replacement in ("Cedar", "river"):
            ambiguous = tokens.copy()
            ambiguous[4] = replacement
            self.assertIsNone(token_anchors(lines, track(ambiguous), 10))
        self.assertIsNone(token_anchors(lines, track(tokens[:3] + tokens[4:]), 10))

    def test_insertion_and_other_track_omission(self):
        lines = ["Amber", "Cedar river", "Amber", "Willow"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river", "hey", "Amber", "Willow"]
        complete = [(i*.5, i*.5+.4, word) for i, word in enumerate(tokens)]
        partial = [row for row in complete if row[2] not in ("oh", "Willow")]

        def align(first, second):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[first, second]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        for tracks in ((complete, partial), (partial, complete)):
            result = align(*tracks)
            self.assertIn("[00:01.500]Cedar river", result)
            self.assertIn("[00:04.000]Willow", result)
        self.assertIsNone(align(complete, [(a+2, b+2, w) for a, b, w in partial]))
        self.assertIsNone(align(complete, partial[:-1]))

    def test_insertions_with_different_missing_lines(self):
        lines = ["Amber", "Cedar river", "Amber", "Willow", "Maple"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river",
                  "hey", "Amber", "Willow", "Maple"]

        def track(skip, shift=0):
            return [(i*.5+shift, i*.5+.4+shift, word)
                    for i, word in enumerate(tokens) if word != skip]

        def align(second):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[track("Willow"), second]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        result = align(track("Maple"))
        self.assertIn("[00:01.500]Cedar river", result)
        self.assertIn("[00:04.000]Willow", result)
        self.assertIn("[00:04.500]Maple", result)
        self.assertIsNone(align(track("Willow")))
        self.assertIsNone(align(track("Maple", 2)))

    def test_split_word_opposite_insertion_with_distinct_gaps(self):
        lines = ["Amber", "Cedar river", "Amber", "Willow", "Maple"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river",
                  "hey", "Amber", "Willow", "Maple"]
        mix = [(i*.5, i*.5+.4, word) for i, word in enumerate(tokens) if word != "Willow"]
        stem = [row for row in mix if row[2] not in ("oh", "Maple")]
        stem += [(4, 4.2, "Will"), (4.2, 4.4, "ow")]

        def align(first, second):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[first, second]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        for tracks in ((mix, stem), (stem, mix)):
            result = align(*tracks)
            self.assertIn("[00:04.000]Willow", result)
            self.assertIn("[00:04.500]Maple", result)
        self.assertIsNone(align(mix, stem[:-1]))
        self.assertIsNone(align(mix, [(a+2, b+2, w) for a, b, w in stem]))

    def test_split_and_insertion_on_same_track(self):
        lines = ["Amber", "Cedar river", "Amber", "Willow", "Maple"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river",
                  "hey", "Amber", "Willow", "Maple"]
        mix = [(i*.5, i*.5+.4, word) for i, word in enumerate(tokens) if word != "Willow"]
        stem = mix[:-1] + [(4, 4.2, "Will"), (4.2, 4.4, "ow")]

        def align(first, second):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[first, second]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        for tracks in ((mix, stem), (stem, mix)):
            result = align(*tracks)
            self.assertIn("[00:04.000]Willow", result)
            self.assertIn("[00:04.500]Maple", result)
        self.assertIsNone(align(mix, stem[:-1]))
        self.assertIsNone(align(mix, stem + [(4.5, 4.8, "Willow")]))
        self.assertIsNone(align(mix, [(a+2, b+2, w) for a, b, w in stem]))

    def test_three_fragments_with_insertion_and_complementary_omissions(self):
        lines = ["Amber", "Cedar river", "Amber", "Willow", "Maple"]
        tokens = ["cedarriverbank", "Amber", "hey", "Cedar", "oh", "river",
                  "hey", "Amber", "Maple"]
        mix = [(i*.5, i*.5+.4, word) for i, word in enumerate(tokens[:-1])]
        stem = mix + [(4, 4.1, "Wi"), (4.1, 4.2, "ll"), (4.2, 4.4, "ow")]
        mix.append((4.5, 4.9, tokens[-1]))

        def align(first, second):
            attempts = []
            with patch("lyric_timing.transcript", side_effect=[first, second]):
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        for tracks in ((mix, stem), (stem, mix)):
            result = align(*tracks)
            self.assertIn("[00:04.000]Willow", result)
            self.assertIn("[00:04.500]Maple", result)
        self.assertIsNone(align(mix, stem[:-1]))
        self.assertIsNone(align(mix, stem[:-1] + [(4.3, 4.4, "ow")]))
        self.assertIsNone(align(mix, stem + [(5, 5.4, "Willow")]))

    def test_ambiguous_fragment_lengths(self):
        from lyric_timing import token_anchors
        words = [(0, 1, "sun"), (1, 2, "lit"), (2, 3, "sky")]
        self.assertIsNone(token_anchors(["sunlit", "sunlitsky"], words, 5, partial=True))

class CompoundTiming(unittest.TestCase):
    def test_compound_with_insertion(self):
        from lyric_timing import partial_anchors
        lines = ["Paper-thin moon", "Silver reeds", "Distant lights"]
        tokens = "Paper thin oh moon Silver reeds Distant lights".split()
        words = [(i*.5, i*.5+.4, token) for i, token in enumerate(tokens)]
        rows, coverage = partial_anchors(lines, words, 10)
        self.assertEqual(coverage, 1)
        self.assertEqual(rows[0][0], 0)
        self.assertIsNone(partial_anchors(lines, words[:1] + words[2:], 10)[0][0])

    def test_written_forms_require_agreement(self):
        lines = ["あおいそら", "｜灯《あかり》のまち", "ひかるうみ"]
        words = [(1, 2, lines[0]), (4, 5, "灯のまち"), (7, 8, lines[2])]
        for shift in (0, 2):
            stem = [(a+shift, b+shift, t) for a, b, t in words]
            with patch("lyric_timing.transcript", side_effect=[words, stem]), patch(
                    "lyric_timing.word_anchors", return_value=([None]*3, 0)):
                attempts = []
                self.assertIsNone(transcribe_lines(lines, "mix", 12, None, None, attempts=attempts))
                result = transcribe_lines(lines, "stem", 12, None, None, attempts=attempts)
                if shift:
                    self.assertIsNone(result)
                else:
                    self.assertIn("[00:04.000]" + lines[1], result)

    def test_short_line_requires_unique_agreement_on_both_tracks(self):
        lines = ["Copper sky", "Oh", "Violet rain"]
        mix = [(1, 2, lines[0]), (2.3, 2.5, "hey"), (3, 3.4, "Oh"), (5, 5.3, "hey"), (6, 7, lines[2])]

        def align(stem):
            with patch("lyric_timing.transcript", side_effect=[mix, stem]):
                attempts = []
                self.assertIsNone(transcribe_lines(lines, "mix", 10, None, None, attempts=attempts))
                return transcribe_lines(lines, "stem", 10, None, None, attempts=attempts)

        self.assertIn("[00:03.000]Oh", align(list(mix)))
        self.assertIsNone(align(mix[:2] + mix[3:]))
        self.assertIsNone(align(mix[:2] + [(4, 4.4, "Oh")] + mix[3:]))
        self.assertIsNone(align(mix[:3] + [(4, 4.4, "Oh")] + mix[3:]))

    def test_short_line_with_complementary_long_lines(self):
        for lines in (["Glass towers", "Blue hills", "Ah", "Red leaves", "Silent harbor"],
                      ["あさのひかり", "しろいくも", "ね", "あおいうみ", "よるのとばり"]):
            words = [(i * 3 + 1, i * 3 + 2, line) for i, line in enumerate(lines)]
            mix = words[:1] + words[2:]
            stem = words[:3] + words[4:]

            def align(track):
                with patch("lyric_timing.transcript", return_value=track), \
                     patch("lyric_timing.match_lines", return_value=None), \
                     patch("lyric_timing.complementary_matches", return_value=None), \
                     patch("lyric_timing.recording_readings", return_value=lines):
                    return transcribe_lines(lines, "stem", 18, None, None, attempts=[mix])

            self.assertIn("[00:07.000]" + lines[2], align(stem))
            self.assertIsNone(align(stem[:2] + stem[3:]))
            self.assertIsNone(align(stem[:3] + [(8, 9, lines[2])] + stem[3:]))
            self.assertIsNone(align(mix))


class BackingTiming(unittest.TestCase):
    def align(self, shift=0, suffix="(silver clouds drift away)"):
        lines = ["Glow " + suffix, "Rise （violet lanterns shimmer）"]
        words = [(1, 2, "Glow"), (5, 6, "Rise")]
        stem = [(a + shift, b + shift, word) for a, b, word in words]
        with patch("lyric_timing.transcript", side_effect=[words, stem]):
            attempts = []
            self.assertIsNone(transcribe_lines(lines, "mix", 12, None, None, attempts=attempts))
            return transcribe_lines(lines, "stem", 12, None, None, attempts=attempts)

    def test_keep_responses(self):
        result = self.align()
        self.assertIn("Glow (silver clouds drift away)", result)
        self.assertIn("Rise （violet lanterns shimmer）", result)

    def test_conflicting_tracks(self):
        self.assertIsNone(self.align(1))

    def test_missing_lead_words(self):
        self.assertIsNone(self.align(suffix="brightly (silver clouds drift away)"))

    def test_short_lead_with_omitted_responses(self):
        for first, short, last, response in (
                ("Clouds lift", "Go", "Lights fade", "(distant echoes linger)"),
                ("あさやけ", "ね", "ゆうぐれ", "（とおくひびくこえ）")):
            lines = [first + response, short + response, last + response]
            mix = [(1, 2, first), (4, 5, short), (8, 9, last)]

            def align(stem):
                with patch("lyric_timing.transcript", return_value=stem), \
                     patch("lyric_timing.match_lines", return_value=None), \
                     patch("lyric_timing.complementary_matches", return_value=None):
                    return transcribe_lines(lines, "stem", 12, None, None, attempts=[mix])

            self.assertIn("[00:04.000]" + lines[1], align(mix))
            self.assertIsNone(align(mix[::2]))
            self.assertIsNone(align(mix[:2] + [(6, 7, short)] + mix[2:]))
            self.assertIsNone(align([mix[0], (5, 6, short), mix[2]]))
            self.assertIsNone(align(mix[:-1]))
