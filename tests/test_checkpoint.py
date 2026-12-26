import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import batch
import lyric_timing as timing


class Checkpoints(unittest.TestCase):
    def test_verified_timing_binds_reference_and_recording(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                timing, "transcript", return_value=[]), patch.object(
                timing, "match_recording", return_value="[00:01.00]ふたり") as match:
            job = Path(folder)
            audio = job / "sample"
            audio.write_bytes(b"sample")

            def resolve(ruby):
                return timing.transcribe_lines([ruby], audio, 30, None, job)

            line = "2人[ふたり]"
            self.assertEqual(resolve(line), resolve(line))
            self.assertEqual(match.call_count, 1)
            next(job.glob("verified-timing-*")).write_bytes(b"broken")
            resolve(line)
            resolve("2人[ににん]")
            audio.write_bytes(b"other")
            resolve(line)
            self.assertEqual(match.call_count, 4)

    def test_remote_separation_requested_before_lyrics(self):
        events = []
        args = SimpleNamespace(channel=None, stem_provider="mel-band", dispatch_gpu=events.append)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, KTV_GPU_REMOTE="1"):
            job = Path(folder)
            audio = job / "sample"
            audio.write_bytes(b"sample")

            def check(*args, **kwargs):
                self.assertEqual(events, [batch.file_digest(audio).hex()])
                raise batch.LyricsNeeded("review")

            with patch.object(batch, "JOBS", job / "jobs"), patch.object(
                    batch, "source_audio", return_value=(audio, 30)), patch.object(
                    batch, "timed_lyrics", check), self.assertRaises(batch.LyricsNeeded):
                batch.process("fixture", args, {}, job)
