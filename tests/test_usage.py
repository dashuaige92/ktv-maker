import tempfile
import unittest
from pathlib import Path
import inference_usage as usage


class Receipts(unittest.TestCase):
    def test_numeric_only_and_partial_log(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            event = b'{"type":"turn.completed","usage":{"input_tokens":88,"cached_input_tokens":23,"output_tokens":7,"text":"private"}}'
            usage.record("translation", usage.completed(event+b"\n"+event), root=root)
            usage.record("debugger", usage.completed(b"invalid"), root=root)
            log = root / "inference.jsonl"
            self.assertNotIn("private", log.read_text())
            with log.open("a") as f:
                f.write("{")
            first = list(usage.summary(root))
            self.assertEqual(first, list(usage.summary(root)))
            self.assertIn("input 88 (cached 23), output 7", first[0])
            self.assertIn("1 incomplete", first[1])
