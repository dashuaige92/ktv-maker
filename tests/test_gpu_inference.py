import hashlib
import io
import os
import unittest
from unittest.mock import patch

import numpy as np

import gpu_inference as gpu


class InferenceTests(unittest.TestCase):
    def setUp(self):
        self.audio = np.zeros(16000, dtype="<f4")

    def reply(self, mode, payload, stale=False):
        data = mode.encode() + b"\n" + self.audio.tobytes()
        wire = io.BytesIO()
        gpu.send(wire, hashlib.sha256(b"" if stale else data).digest() + payload)
        wire.seek(0)
        with patch.object(gpu.socket, "AF_UNIX", 1, create=True), patch.object(
                gpu.socket, "socket") as sock:
            conn = sock.return_value.__enter__.return_value
            stream = conn.makefile.return_value.__enter__.return_value
            stream.read.side_effect = wire.read
            return gpu.request(mode, self.audio)

    def test_words(self):
        words = b'[[0,0.5,"test"]]'
        self.assertEqual(self.reply("medium-ja", words), [[0, .5, "test"]])
        with self.assertRaises(ValueError):
            self.reply("medium-ja", words, stale=True)
        with self.assertRaises(ValueError):
            self.reply("base-auto", b'[[0,NaN,"test"]]')

    def test_emissions(self):
        valid = np.full((49, 32), -np.log(32), dtype="<f4")
        self.assertEqual(tuple(self.reply("nextfire", valid.tobytes()).shape), (49, 32))
        with self.assertRaises(ValueError):
            self.reply("nextfire", valid[:-1].tobytes())
        with self.assertRaises(ValueError):
            self.reply("nextfire", self.audio[:49*32].tobytes())

    def test_interrupted_then_retry(self):
        with patch.dict(os.environ, KTV_INFERENCE_REMOTE="1"), patch.object(
                gpu, "request", side_effect=[EOFError(), []]):
            self.assertIsNone(gpu.remote("medium-ja", self.audio))
            self.assertEqual(gpu.remote("medium-ja", self.audio), [])
        with self.assertRaises(ValueError):
            gpu.receive(io.BytesIO(gpu.HEADER.pack(2, bytes(32)) + b"x"))
