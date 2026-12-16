import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import batch
import hybrid
from ktv import parse_lrc


class Hybrid(unittest.TestCase):
    def test_word_end_rejects_late_noise_but_keeps_a_held_vowel(self):
        import torch
        vocab = {"a": 1, "b": 2}
        p = torch.full((170, 3), -10.)
        p[:, 0] = 0
        self.assertIsNone(hybrid.word_candidate(p, vocab, 0, ("a","b"), 20))
        p[3:12, 1] = 2
        p[14:30, 2] = 2
        p[158:, 2] = 1
        short, _ = hybrid.word_candidate(p, vocab, 0, ("a","b"), 20)
        self.assertLess(short[-1], 800)
        p[30:158, 2] = 2
        held, _ = hybrid.word_candidate(p, vocab, 0, ("a","b"), 20)
        self.assertGreater(held[-1], 3000)

    def test_match_requires_similar_audio_and_fitting_window(self):
        import numpy as np
        rng = np.random.default_rng(42)
        audio = rng.normal(size=16000*6).astype("float32")
        ref, cue = parse_lrc("[00:00.00]Sing now\n[00:03.00]Sing now\n[00:06.00]")
        times = [100, 350, 900]
        self.assertIsNone(hybrid.match_shift(audio, ref, cue, times))
        audio[49600:65600] = audio[:16000]
        self.assertEqual(hybrid.match_shift(audio, ref, cue, times)[1], [200,450,1000])
        self.assertIsNone(hybrid.match_shift(audio, ref, cue, [100,350,2990]))

    def test_hybrid_accepts_silent_lead_and_preserves_the_rest(self):
        import numpy as np
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, mix, primary = [root / x for x in ("song.lrc", "mix.wav", "enhanced.lrc")]
            mix.write_bytes(b"source")
            source.write_text("[00:00.00]Sing now (Ah)\n[00:03.00]Blue sky\n[00:05.00]")
            primary.write_text("[00:00.00]<00:00.00>Sing now (Ah)<00:03.00>\n"
                               "[00:03.00]<00:03.00>Blue <00:03.55>sky<00:04.10>\n")
            report = [dict(status=s, route="ja-en", blank_marker_relaxed=False)
                      for s in ("model_fallback", "enhanced")]
            (root/"timing-report.json").write_text(json.dumps(report))
            samples = np.ones(80000, dtype="float32")
            lead = samples.copy()
            lead[:48000] = 0
            args = (primary, source, root/"vocals.wav", mix, root, None, "cpu")
            with patch("lyric_align.stages._decode_audio", side_effect=[lead,samples]*2), \
                    patch("hybrid.chant_windows", return_value={0:([100,420,970],.9,"mix_ctc")}) as retry:
                out = hybrid.hybrid(*args)
                self.assertEqual(out, hybrid.hybrid(*args))
                self.assertEqual(retry.call_count, 1)
                self.assertEqual(retry.call_args.args[1], {0:("sing","now")})
                cues = parse_lrc(out.read_text())
                self.assertEqual(cues[0].segments[-1], (970, 3000, " (Ah)"))
                self.assertEqual(cues[1].segments, parse_lrc(primary.read_text())[1].segments)
                mix.write_bytes(b"changed")
                self.assertNotEqual(out, hybrid.hybrid(*args))

    def test_batch_uses_original_for_retry(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"timing-report.json").write_text("[]")
            with patch("batch.run", return_value="done\n"+str(root/"enhanced.lrc")) as run:
                batch.enhance_lyrics(root/"input.lrc",root/"backing.flac",30,
                    SimpleNamespace(nextfire=root, chinese_model=None),root,root/"original.m4a")
            args = run.call_args.args
            self.assertEqual(args[args.index("--mix")+1], root/"original.m4a")
            self.assertEqual(args[args.index("--vocals")+1], root/"lead-vocal.flac")
