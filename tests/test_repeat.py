import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import acoustic_repeat
import batch
from lyric_timing import cpu_threads


class RepeatRepair(unittest.TestCase):
    def test_local_only(self):
        flags = [dict(kind="stretched", start_ms=x) for x in (5000, 9000, 56000)]
        flags.append(dict(kind="squeezed", start_ms=30000))
        self.assertEqual(acoustic_repeat.windows(flags, 60000), [(0, 15500), (45000, 60000)])
        self.assertLessEqual(cpu_threads(), 4)
        self.assertGreaterEqual(cpu_threads(), 1)

    def test_timeout_and_squeeze_preserve_original(self):
        for kind in ("squeezed", "stretched"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                base = root / "enhanced.lrc"
                flags = [dict(kind=kind, start_ms=15000)]
                (root / "timing-report.json").write_text(json.dumps([{"sweep_flags": flags}]))
                args = SimpleNamespace(nextfire=root, chinese_model=None)
                with patch.object(batch, "run", side_effect=["baseline\n" + str(base),
                        subprocess.TimeoutExpired("repeat", 90)]) as run:
                    result = batch.enhance_lyrics(root / "song.lrc", root / "mix.flac", 60, args, root)
                self.assertEqual(result, (base, "baseline", flags, []))
                self.assertEqual(run.call_count, 2 if kind == "stretched" else 1)
                if kind == "stretched":
                    self.assertEqual(run.call_args.kwargs["timeout"], 90)
