import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from filelock import FileLock
import housekeeping as h


class Retention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = self.root / "playlist-jobs/abcdefghijk"
        self.job.mkdir(parents=True)
        self.video = self.root / ("a" * 64) / "karaoke.mp4"
        self.video.parent.mkdir()
        self.video.write_bytes(b"test")
        self.ocr = self.job / "ocr-source.webm"
        self.ocr.write_bytes(b"test")
        self.data = dict(status="uploaded", id=self.job.name, url="test", video=str(self.video),
                         sha256=h.file_digest(self.video).hex())
        self.receipt = self.job / "upload-UCtest.json"
        self.receipt.write_text(json.dumps(self.data))
        self.future = time.time() + 8*h.DAY

    def cleanup(self):
        return h.prune(self.root, now=self.future, apply=True)

    def test_resume(self):
        self.assertEqual(self.cleanup(), 0)
        h.confirm(self.job, "UCtest", self.data)
        self.assertEqual(h.prune(self.root, now=self.future), 8)
        self.video.unlink()  # interrupted after the first deletion
        self.assertEqual(self.cleanup(), 4)
        self.assertEqual(self.cleanup(), 0)
        self.assertTrue(self.receipt.exists())

    def test_guards(self):
        h.confirm(self.job, "UCtest", self.data)
        with FileLock(str(self.job / "job.lock")):
            self.assertEqual(self.cleanup(), 0)
        pending = self.job / "upload-UCtest.replacement.json"
        pending.touch()
        self.assertEqual(self.cleanup(), 0)
        pending.unlink()
        self.video.write_bytes(b"changed")
        self.assertEqual(self.cleanup(), 4)
        self.assertTrue(self.video.exists())

    def test_pressure(self):
        h.confirm(self.job, "UCtest", self.data)
        with patch.object(h, "free_bytes", return_value=9*h.GIB):
            self.assertEqual(h.prune(self.root, now=time.time()+2*h.DAY), 0)
            self.assertTrue(h.ready(self.root))
        with patch.object(h, "free_bytes", return_value=3*h.GIB):
            self.assertFalse(h.ready(self.root))
            self.assertEqual(h.prune(self.root, now=time.time()+2*h.DAY, apply=True), 8)
        self.assertTrue(self.receipt.exists())
