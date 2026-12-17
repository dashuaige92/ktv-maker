import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import astra_lyrics as a


class AstraTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)

    def run_song(self):
        return a.translate(["朝", "夜", "朝"], ["夜"], {"朝": "Morning"}, cache=self.cache)

    @patch.dict(os.environ, KTV_ASTRA_MODE="codex")
    @patch("astra_lyrics.require_chatgpt", new=lambda: None)
    @patch("astra_lyrics.codex_rows", return_value=[{"id": 1, "english": "Night"}])
    def test_migration(self, call):
        with patch.object(a, "MODEL", a.LEGACY):
            self.run_song()
        with patch.object(a, "MODEL", "gpt-6.2-sol"):
            self.assertEqual(self.run_song(), {"夜": "Night"})
            old = next(self.cache.glob("*.json"))
            old.rename(old.with_suffix(".pending"))
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                self.run_song()
        call.assert_called_once()

    @patch.dict(os.environ, KTV_ASTRA_MODE="codex")
    @patch("astra_lyrics.require_chatgpt", new=lambda: None)
    @patch("astra_lyrics.codex_rows", return_value=[{"id": 1, "english": "Night"}])
    def test_context_and_replay(self, call):
        self.assertEqual(self.run_song(), {"夜": "Night"})
        self.run_song()
        call.assert_called_once()
        self.assertEqual(len(json.loads(call.call_args.args[0])["rows"]), 3)

    @patch.dict(os.environ, KTV_ASTRA_MODE="api", OPENAI_API_KEY="mock")
    @patch("astra_lyrics.requests.post")
    def test_api(self, post):
        response = post.return_value
        response.status_code = 200
        text = json.dumps({"lines": [{"id": 1, "english": "Night"}]})
        response.json.return_value = {"status": "completed", "output": [{"type": "message",
            "content": [{"type": "output_text", "text": text}]}]}
        self.assertEqual(self.run_song(), {"夜": "Night"})
        self.assertFalse(post.call_args.kwargs["json"]["store"])

    @patch.dict(os.environ, KTV_ASTRA_MODE="codex")
    @patch("astra_lyrics.require_chatgpt", new=lambda: None)
    @patch("astra_lyrics.codex_rows", return_value=[])
    def test_bad_response_blocks_retry(self, call):
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.run_song()
        call.assert_called_once()

    @patch.dict(os.environ, KTV_ASTRA_MODE="codex")
    @patch("astra_lyrics.shutil.which", return_value="/usr/local/bin/codex")
    @patch("astra_lyrics.subprocess.run", return_value=Mock(returncode=0, stdout=b"", stderr=b"Logged in using an API key"))
    @patch("astra_lyrics.requests.post")
    def test_no_paid_fallback(self, post, run, which):
        with self.assertRaisesRegex(ValueError, "ChatGPT login"):
            self.run_song()
        post.assert_not_called()
        self.assertFalse(list(self.cache.glob("*.pending")))
