from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import backlog
import batch
import gpu_bridge as gpu
import mel_band


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = backlog.open_db(self.root, "test")
        self.addCleanup(self.db.close)
        self.source = self.root / "sources" / "aaaaaaaaaaa.m4a"
        self.source.parent.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "sine=duration=0.5", self.source], check=True)
        self.digest = gpu.file_digest(self.source).hex()
        with self.db:
            self.db.execute("INSERT INTO requests(id,author,phase) VALUES(1,'me','ready')")
            for video in ("aaaaaaaaaaa", "bbbbbbbbbbb"):
                self.db.execute("INSERT INTO tracks(request,video) VALUES(1,?)", (video,))
            backlog.put(self.db, "gpu:aaaaaaaaaaa", self.digest)

    def exchange(self, data):
        gpu.serve(self.db, BytesIO(data), BytesIO(), self.root)

    @patch.dict(os.environ, KTV_GPU_REMOTE="1")
    def test_disconnect_and_resume(self):
        args = SimpleNamespace(stem_provider="mel-band")
        with patch.object(batch, "JOBS", self.root / "playlist-jobs"):
            with self.assertRaises(batch.GpuPending):
                batch.split_track(self.source, args, True)
            stem = self.root / "test.flac"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", self.source, stem], check=True)
            packet = BytesIO()
            gpu.send(packet, stem)
            pair = packet.getvalue() * 2
            with self.assertRaises(ValueError):
                self.exchange(pair[:-10])
            self.assertEqual(backlog.next_track(self.db, 0)["video"], "bbbbbbbbbbb")
            self.exchange(pair)
            self.assertIsNone(backlog.get(self.db, "gpu:aaaaaaaaaaa"))
            self.assertTrue(batch.split_track(self.source, args, True).exists())
            with self.db:
                backlog.put(self.db, "gpu:aaaaaaaaaaa", self.digest)
            self.exchange(b"")
            self.assertIsNone(backlog.get(self.db, "gpu:aaaaaaaaaaa"))

    @patch.dict(os.environ, KTV_GPU_REMOTE="1")
    def test_full_vocal_disconnect_and_resume(self):
        model = gpu.split.FULL_VOCAL_MODEL
        with patch.object(batch, "JOBS", self.root / "playlist-jobs"):
            with self.assertRaises(batch.GpuPending) as pending:
                batch.full_vocal_track(self.source)
            self.assertEqual(str(pending.exception), f"{model}:{self.digest}")
            with self.db:
                backlog.put(self.db, "gpu:aaaaaaaaaaa", str(pending.exception))
            stem = self.root / "test.flac"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", self.source, stem], check=True)
            packet = BytesIO()
            gpu.send(packet, stem)
            with self.assertRaises(ValueError):
                self.exchange(packet.getvalue()[:-10])
            with self.assertRaises(batch.GpuPending):
                batch.full_vocal_track(self.source)
            reply = BytesIO()
            gpu.serve(self.db, BytesIO(packet.getvalue()), reply, self.root)
            self.assertEqual(reply.getvalue().splitlines()[0], f"{model} aaaaaaaaaaa".encode())
            self.assertEqual(batch.full_vocal_track(self.source).read_bytes(), stem.read_bytes())
            self.assertIsNone(backlog.get(self.db, "gpu:aaaaaaaaaaa"))

    def test_cancel(self):
        self.assertEqual(backlog.cancel(self.db, 1, None, lambda video: False), 2)
        self.assertIsNone(backlog.get(self.db, "gpu:aaaaaaaaaaa"))
        self.exchange(b"")
        self.assertFalse((self.root / "stems").exists())

    @patch("gpu_bridge.client")
    def test_quit_after_exchange(self, client):
        stop = gpu.threading.Event()
        def finish(command):
            stop.set()
            return True
        client.side_effect = finish
        with patch.object(gpu, "WORK", self.root):
            gpu.listen("test", stop)
        client.assert_called_once()

    def test_cpu_refused(self):
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
        with patch.dict(sys.modules, {"torch": torch, "audio_separator.separator": SimpleNamespace(Separator=object)}):
            with self.assertRaisesRegex(ValueError, "CUDA"):
                mel_band.separate(self.root)

    def test_interrupted_client_requires_release(self):
        folder = self.root / "gpu-aaaaaaaaaaa-12345678"
        folder.mkdir()
        source = folder / "source.m4a"
        source.write_bytes(b"source")
        stem = folder / "lead-vocal.flac"
        stem.write_bytes(b"lead")
        with patch.object(gpu, "WORK", self.root), patch.object(subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b""
            gpu.clean_interrupted(["ssh", "serve"])
            self.assertTrue(source.is_file() and stem.is_file())
            run.return_value.stdout = b"release"
            gpu.clean_interrupted(["ssh", "serve"])
            gpu.clean_interrupted(["ssh", "serve"])
            self.assertFalse(source.exists() or stem.exists())
            self.assertEqual(run.call_count, 2)
