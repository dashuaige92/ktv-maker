import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import split


class StemTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "fixture.wav"
        self.source.write_bytes(b"mock source")
        self.argv = ["split.py", str(self.source), "--work-dir", str(self.root)]

    @patch.dict(os.environ, {}, clear=True)
    @patch("split.split")
    @patch("split.local_split")
    def test_provider_selection(self, local, paid):
        with patch.object(sys, "argv", self.argv):
            split.main()
            paid.assert_not_called()
            os.environ["KTV_STEM_PROVIDER"] = "lalal"
            split.main()
        with patch.object(sys, "argv", self.argv + ["--stem-provider", "mel-band"]):
            split.main()
        self.assertEqual(local.call_count, 2)
        paid.assert_called_once()
        self.assertTrue(paid.call_args.args[1].name.endswith("-lead-back-auto-flac"))
        self.assertNotEqual(local.call_args.args[1], paid.call_args.args[1])
        with self.assertRaises(ValueError):
            split.provider_name("unknown")

    @patch("split.post")
    @patch("split.audio_duration", return_value=20)
    @patch("split.mel_band.PYTHON", Path(sys.executable))
    @patch("split.subprocess.run")
    def test_interruption_then_retry_and_reuse(self, run, duration, post):
        run.return_value.returncode = 1
        run.return_value.stderr = b"runtime error"
        with self.assertRaisesRegex(ValueError, "runtime error"):
            split.local_split(self.source, self.root)
        self.assertFalse((self.root / "backing-track.flac").exists())

        def generate(command, **kwargs):
            if command[0] != "ffmpeg":
                for name in ("backing-track.flac", "lead-vocal.flac"):
                    (command[-1] / name).touch()
            return run.return_value

        run.return_value.returncode = 0
        run.side_effect = generate
        backing = split.local_split(self.source, self.root)
        self.assertTrue(backing.is_file())
        self.assertTrue(backing.with_name("lead-vocal.flac").is_file())
        run.reset_mock()
        self.assertEqual(split.local_split(self.source, self.root), backing)
        run.assert_not_called()
        post.assert_not_called()
