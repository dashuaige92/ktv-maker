import unittest
from unittest.mock import patch

import audio_anchors as a


class AudioAnchors(unittest.TestCase):
    def test_chorus_order(self):
        song = "go home now we fly above go home now".split()
        heard = "go home now we fly above go home now go home now".split()
        pairs = a.match(song, heard)
        self.assertEqual(len(pairs), len(song))
        self.assertEqual(pairs[4], 4)
        self.assertEqual(sorted(set(pairs.values())), list(pairs.values()))

    def test_display_text(self):
        text = "Héllo, - thе moon!"
        words = a.tokenize([text])
        self.assertEqual("".join(w for _, w, _ in words), text)
        self.assertEqual([x[2] for x in words], ["hello", "the", "moon"])
        self.assertFalse(a.tokenize(["Mixed 星空"]))

    @patch("audio_anchors.emissions")
    def test_check_words_and_missing_reference(self, infer):
        import numpy as np
        lines = ["a b c d e f"] * 4
        tokens = "abcdef" * 4
        times = [i * .3 + (30 if i >= 12 else 0) for i in range(24)]
        transcript = [(t, t + .1, c) for t, c in zip(times, tokens)]
        scores = np.full((1900, 7), -20., dtype="f")
        scores[:, 0] = 0
        vocab = {c: i + 1 for i, c in enumerate("abcdef")}
        for t, c in zip(times, tokens):
            scores[round(t * 50), vocab[c]] = 10
        infer.return_value = scores, vocab
        args = (38, None, None, 1)
        self.assertIsNone(a.refine(["one two three"] * 12, transcript, *args))
        infer.assert_not_called()
        result = a.refine(lines, transcript, *args)
        self.assertIn("[00:33.610]", result)
        self.assertEqual(len(a.parse_lrc(result)), 4)
        self.assertEqual(result, a.refine(lines, transcript, *args))
        late = [(t + (i % 2), e + (i % 2), c) for i, (t, e, c) in enumerate(transcript)]
        self.assertIsNone(a.refine(lines, late, *args))
