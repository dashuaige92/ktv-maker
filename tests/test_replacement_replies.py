import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import backlog
import batch
import playlist_worker as worker


class ReplacementReplies(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = backlog.open_db(self.root, "channel")
        self.addCleanup(self.db.close)
        self.old = "https://www.youtube.com/watch?v=abcdefghijk"
        self.new = "https://www.youtube.com/watch?v=12345678901"
        self.body = "Playlist finished (2/2)\n" + self.old + "\nhttps://youtu.be/otherSong01"
        with self.db:
            backlog.submit(self.db, "c", "parent", "requester", "playlist", True)
            self.db.execute("INSERT INTO tracks(request,video,result,url) VALUES(1,'song','completed',?)",
                            (self.old,))
            self.db.execute("INSERT INTO replies(request,kind,body,sent) VALUES(1,'2',?,1)",(self.body,))
        self.reply = dict(id="reply", snippet=dict(parentId="parent", authorChannelId=dict(value="channel"),
                                                   textOriginal=self.body))

    def enqueue(self):
        backlog.replacement(self.db, "song", self.old, self.new)

    def test_replacement_transition_repeated(self):
        job = self.root/"song"
        job.mkdir()
        pending = job/"pending.json"
        record = dict(id="song", title="Sample", url=self.new, privacy="public", status="uploaded")
        for _ in range(2):
            pending.write_text(json.dumps(dict(previous=dict(url=self.old),replacement=record)))
            with patch("batch.run"):
                batch.finish_replacement(job/"upload.json", pending, "channel")
        self.assertEqual(self.db.execute("SELECT url FROM tracks").fetchone()[0], self.new)
        self.assertEqual(self.db.execute("SELECT count(*) FROM reply_edits").fetchone()[0], 1)

    @patch("playlist_worker.api")
    def test_interrupted_put_and_repeated_run(self, api):
        self.enqueue()
        with patch("playlist_worker.comment_pages",return_value=[self.reply]):
            api.side_effect = OSError("response lost")
            with self.assertRaises(OSError):
                worker.edit_replies(None,"channel",self.db)
            expected = self.body.replace(self.old,self.new)
            self.assertEqual(api.call_args.kwargs["json"],dict(id="reply",snippet=dict(textOriginal=expected)))
            self.reply["snippet"]["textOriginal"] = expected
            worker.edit_replies(None,"channel",self.db)
            self.enqueue()
            worker.edit_replies(None,"channel",self.db)
            api.assert_called_once()
            self.assertEqual(self.db.execute("SELECT body FROM replies").fetchone()[0], expected)

    @patch("playlist_worker.api")
    def test_do_not_overwrite_edited_or_foreign_comments(self, api):
        self.enqueue()
        foreign = dict(id="other",snippet=dict(self.reply["snippet"],authorChannelId=dict(value="other")))
        self.reply["snippet"]["textOriginal"] += " edited"
        with patch("playlist_worker.comment_pages",return_value=[self.reply,foreign]):
            worker.edit_replies(None,"channel",self.db)
        api.assert_not_called()
        self.assertEqual(self.db.execute("SELECT status FROM reply_edits").fetchone()[0], "skipped")

    def test_unsent_reply_updates_without_edit(self):
        with self.db:
            self.db.execute("UPDATE replies SET sent=0")
        self.enqueue()
        worker.edit_replies(None,"channel",self.db)
        row = self.db.execute("SELECT body,sent FROM replies").fetchone()
        self.assertIn(self.new,row["body"])
        self.assertFalse(row["sent"])
