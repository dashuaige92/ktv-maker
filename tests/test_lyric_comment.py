from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import lyric_comment as lc


class LyricCommentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name) / "source"
        self.job.mkdir()
        self.lyric = self.job / "test.lrc"
        self.lyric.write_text("[00:00.00]Sing along\n[00:02.00]", encoding="utf-8")
        self.record = {"url": "https://youtu.be/0123456789a", "privacy": "public",
                       "lyric_comment": lc.prepare(self.job, self.lyric, {})}
        self.item = {"id": "0123456789a", "snippet": {"channelId": "owner"},
                     "status": {"privacyStatus": "public"}}
        self.api = Mock()
        self.api.request.return_value.status_code = 200
        self.top = {"id": "comment_1", "snippet": {"authorChannelId": {"value": "owner"},
                                                 "textOriginal": "Sing along"}}
        self.thread = {"snippet": {"topLevelComment": self.top}}
        self.api.request.return_value.json.return_value = self.thread

    def finish(self):
        return lc.finish(self.job, "owner", self.record, self.api, self.item)

    def test_repeat_and_inline(self):
        src = "[00:00.00]<00:00.00>｜空《そら》<00:01.00>から<00:02.00>\n[00:02.00]｜空《そら》から\n[00:04.00]"
        result = lc.format_lyrics(src, {"空から": "From the sky"})
        self.assertEqual(result.split("\n\n"), ["sorakara\nFrom the sky\n空から"] * 2)

    def test_full_length_and_overflow(self):
        path = self.job / "draft.txt"
        for length, expected in [(10000, "ready"), (10001, "invalid_length")]:
            path.write_text("界" * length, encoding="utf-8")
            self.record["lyric_comment"] = lc.prepare(self.job, self.lyric, {"lyric_comment": str(path)})
            self.assertEqual(self.record["lyric_comment"]["status"], expected)
        self.finish()
        self.api.request.assert_not_called()

    def test_post_once_and_replay(self):
        self.assertEqual(self.finish()["status"], "posted")
        self.assertEqual(self.finish()["status"], "posted")
        self.api.request.assert_called_once()
        snippet = self.api.request.call_args.kwargs["json"]["snippet"]
        self.assertEqual(snippet["videoId"], self.item["id"])
        self.assertEqual(snippet["topLevelComment"]["snippet"]["textOriginal"], "Sing along")

    def test_lost_response_reconciles_only_own_comment(self):
        self.api.request.side_effect = TimeoutError
        self.finish()
        other = json.loads(json.dumps(self.thread))
        other["snippet"]["topLevelComment"]["snippet"]["authorChannelId"]["value"] = "different"
        self.api.get.return_value.json.return_value = {"items": [other]}
        self.assertEqual(self.finish()["status"], "sending")
        self.api.get.return_value.json.return_value = {"items": [self.thread]}
        result = self.finish()
        self.assertEqual(result["status"], "posted")
        self.assertIn("lc=comment_1", result["url"])
        self.api.request.assert_called_once()

    def test_legacy_private_mismatch_and_tampering(self):
        lc.finish(self.job, "owner", {"url": self.record["url"]}, self.api, self.item)
        self.item["status"]["privacyStatus"] = "private"
        self.finish()
        self.item["status"]["privacyStatus"] = "public"
        self.item["snippet"]["channelId"] = "other"
        self.finish()
        self.item["snippet"]["channelId"] = "owner"
        next(self.job.glob("lyrics-*.txt")).write_text("Changed", encoding="utf-8")
        self.finish()
        self.api.request.assert_not_called()

    def test_worker_budget_does_not_leave_uncertain_insert(self):
        self.api.request.side_effect = lc.BudgetReached()
        with self.assertRaises(lc.BudgetReached):
            self.finish()
        self.api.request.side_effect = None
        self.assertEqual(self.finish()["status"], "posted")
        self.assertEqual(self.api.request.call_count, 2)

    def test_cli_replay_uses_saved_receipt(self):
        import batch
        import sys
        from types import SimpleNamespace
        channel = "UC" + "a" * 22
        source = "abcdefghijk"
        job = self.job.parent / source
        self.job.rename(job)
        state = job / f"upload-{channel}.json"
        state.write_text(json.dumps(dict(self.record, status="uploaded")), encoding="utf-8")
        item = dict(self.item, snippet={"channelId": channel})
        with (patch.object(batch, "JOBS", job.parent),
              patch.object(batch, "publish") as publish,
              patch.object(lc.Credentials, "from_authorized_user_file",
                           return_value=SimpleNamespace(scopes=[lc.upload.MANAGE_SCOPE])),
              patch.object(lc, "AuthorizedSession") as session,
              patch.object(lc.upload, "verify_channel"),
              patch.object(lc.upload, "owned_video", return_value=item),
              patch.object(sys, "stdout"),
              patch.object(sys, "argv", ["batch.py", "https://youtu.be/" + source, "--channel", channel])):
            session.return_value.__enter__.return_value = self.api
            batch.main()
            batch.main()
            publish.assert_not_called()
            self.api.request.assert_called_once()
