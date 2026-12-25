from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import backlog
import batch
import catalogue
import upload


class Reupload(unittest.TestCase):
    @patch("upload.owned_video")
    def test_title_only_once(self, owned):
        session = Mock()
        old = dict(id="old", snippet=dict(title="Song", description="Description",
                   categoryId="10", tags=["KTV"], defaultLanguage="en", channelId="owner"))
        new = dict(status=dict(privacyStatus="public", uploadStatus="processed"),
                   processingDetails=dict(processingStatus="succeeded"))
        owned.side_effect = [new, old, new, old]
        session.put.return_value.status_code = 200
        session.put.return_value.json.return_value = {"snippet":{"title":"Song (deprecated)"}}
        upload.retire_video(session,"owner","old","new","public",preserve=True)
        fields = session.put.call_args.kwargs["json"]["snippet"]
        self.assertEqual(fields, dict(title="Song (deprecated)", description="Description",
                         categoryId="10", tags=["KTV"], defaultLanguage="en"))
        old["snippet"]["title"] = fields["title"]
        upload.retire_video(session,"owner","old","new","public",preserve=True)
        session.put.assert_called_once()
        session.delete.assert_not_called()

    @patch("upload.owned_video")
    def test_failed_processing_never_changes_original(self, owned):
        session = Mock()
        owned.return_value = dict(status=dict(uploadStatus="rejected"))
        with self.assertRaises(ValueError):
            upload.retire_video(session,"owner","old","new","public",preserve=True)
        session.put.assert_not_called()
        session.delete.assert_not_called()

    @patch("batch.run")
    def test_interrupted_rename_cannot_switch_modes(self, run):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder)
            pending, state = job/"pending.json", job/"receipt.json"
            old = dict(url="https://youtu.be/abcdefghijk")
            new = dict(title="Song", url="https://youtu.be/12345678901", privacy="public")
            pending.write_text(json.dumps(dict(previous=old, replacement=new, preserve=True)))
            with self.assertRaises(ValueError):
                batch.finish_replacement(state, pending, "owner")
            run.assert_not_called()
            run.side_effect = [ValueError("lost response"), "ok"]
            with self.assertRaises(ValueError):
                batch.finish_replacement(state, pending, "owner", preserve=True)
            self.assertTrue(pending.exists())
            batch.finish_replacement(state, pending, "owner", preserve=True)
            self.assertFalse(pending.exists())
            self.assertEqual(json.loads((job/"previous-owner-abcdefghijk.json").read_text()), old)
            for call in run.call_args_list:
                self.assertIn("--preserve",call.args)
                self.assertIn("retire",call.args)

    def test_catalogue_restart_and_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = "abcdefghijk"
            job = root/video
            job.mkdir()
            (job/"upload-owner.json").write_text(json.dumps(dict(id=video,privacy="public",url="new")))
            plan = root/"reupload-owner.json"
            plan.write_text(json.dumps(dict(active=True,songs={video:dict(previous="old")})))
            with closing(backlog.open_db(root,"owner")) as db, patch.object(batch,"JOBS",root), \
                    patch.object(batch,"process") as process, patch("catalogue.housekeeping.ready",return_value=True), \
                    patch("scheduling.schedule",side_effect=[dict(background=False),dict(background=True)]):
                for expected in [True,False]:
                    catalogue.run_one({"channel":"owner"},db,backlog.Meter(db),Mock())
                    self.assertEqual(json.loads(plan.read_text())["active"],expected)
                process.assert_not_called()
