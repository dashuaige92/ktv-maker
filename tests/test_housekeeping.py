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
        self.future = time.time() + 2*h.HOUR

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
            self.assertEqual(h.prune(self.root, now=time.time()+h.HOUR-1), 0)
            self.assertTrue(h.ready(self.root))
        with patch.object(h, "free_bytes", return_value=3*h.GIB):
            self.assertFalse(h.ready(self.root))
            self.assertEqual(h.prune(self.root, now=time.time()+h.HOUR, apply=True), 8)
        self.assertTrue(self.receipt.exists())

    def audio(self):
        source = self.root / "sources" / (self.job.name + ".m4a")
        source.parent.mkdir()
        source.write_bytes(b"original")
        stem = self.root / "stems" / (h.file_digest(source).hex() + "-lead-back-auto-flac") / "lead-vocal.flac"
        stem.parent.mkdir(parents=True)
        stem.write_bytes(b"lead")
        alias = self.root / "alignment/a/zh/audio.flac"
        alias.parent.mkdir(parents=True)
        alias.hardlink_to(stem)
        sibling = alias.parents[1] / "ja-en/audio.flac"
        sibling.parent.mkdir()
        sibling.hardlink_to(stem)
        mix = alias.parent / "hybrid-test/mix.flac"
        mix.parent.mkdir()
        mix.write_bytes(b"mix")
        h.confirm(self.job, "UCtest", self.data)
        return source, stem, alias, mix

    def test_hour_and_interrupted_audio_cleanup(self):
        source, stem, alias, mix = self.audio()
        stamp = (self.job / "processed-UCtest.json").stat().st_mtime
        self.assertEqual(h.prune(self.root, now=stamp+3599, apply=True), 0)
        self.assertEqual(h.prune(self.root, now=stamp+3600), 23)
        mix.unlink()
        self.assertEqual(self.cleanup(), 20)
        self.assertFalse(any(p.exists() for p in (source, stem, alias, self.video)))
        self.assertFalse(list((self.root / "alignment").rglob("*.flac")))
        self.assertEqual(self.cleanup(), 0)

    def test_shared_with_failed_request(self):
        source, stem, alias, mix = self.audio()
        other = source.with_name("otherSong01.m4a")
        other.write_bytes(source.read_bytes())
        self.cleanup()
        self.assertFalse(source.exists())
        self.assertTrue(all(p.exists() for p in (other, stem, alias, mix)))

    def test_pending_and_changed_audio(self):
        import backlog
        source, stem, alias, mix = self.audio()
        db = backlog.open_db(self.job.parent, "test")
        self.addCleanup(db.close)
        with db:
            db.execute("INSERT INTO tracks(video) VALUES(?)", (self.job.name,))
        self.assertEqual(self.cleanup(), 0)
        with db:
            db.execute("UPDATE tracks SET result='completed'")
        source.write_bytes(b"changed")
        self.assertEqual(self.cleanup(), 8)
        self.assertTrue(source.exists() and stem.exists())

    def test_gpu_release(self):
        source, *_ = self.audio()
        digest = h.file_digest(source).hex()
        args = self.root, "UCtest", self.job.name
        self.assertFalse(h.gpu_release(*args, digest))
        with patch.object(h.time, "time", return_value=self.future):
            self.cleanup()
            self.assertTrue(h.gpu_release(*args, digest))
            self.assertFalse(h.gpu_release(*args, "0"*64))
            self.receipt.write_text(json.dumps(dict(self.data, url="different")))
            self.assertFalse(h.gpu_release(*args, digest))
