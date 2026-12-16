from unittest import TestCase
from public_status import public_song


class PublicStatus(TestCase):
    def test_allowlist(self):
        song = dict(id="abcdefghijk",title="Example",status="Failed",reason="internal",
                    fix="private",url="https://youtu.be/12345678901",runs=[dict(
                    stages=[["Alignment",23],["private",35]],end=39,detail="secret")])
        self.assertEqual(public_song(song),dict(id="abcdefghijk",title="Example",
                         status="Failed",times={"Alignment":12}))
        song.update(status="Completed",past=["private"])
        self.assertEqual(public_song(song)["upload"],"12345678901")
        song["url"]="file:///secret"
        self.assertNotIn("upload", public_song(song))

    def test_bad_identifier(self):
        self.assertIsNone(public_song(dict(id="invalid",status="Completed")))

    def test_public_dates(self):
        data = public_song(dict(id="abcdefghijk", title="Test", status="Queued",
                                queued_at=1800000000.2, started_at="private", finished_at=None))
        self.assertEqual(data["queued_at"], 1800000000)
        self.assertNotIn("started_at", data)
        self.assertNotIn("finished_at", data)

    def test_timestamps_survive_reopen_and_repeated_finish(self):
        import backlog
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from contextlib import closing
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with closing(sqlite3.connect(root / "backlog-test.sqlite3")) as db, db:
                db.execute("CREATE TABLE tracks(id INTEGER PRIMARY KEY,request,video,result,reason,url,flagged)")
                db.execute("INSERT INTO tracks(id) VALUES(1)")
            with closing(backlog.open_db(root, "test")) as db, db:
                db.execute("UPDATE tracks SET result='failed' WHERE id=1")
                db.execute("INSERT INTO tracks(id) VALUES(2)")
                db.execute("UPDATE tracks SET result='completed' WHERE id=2")
                db.execute("UPDATE track_times SET finished=123 WHERE track=2")
            with closing(backlog.open_db(root, "test")) as db, db:
                db.execute("UPDATE tracks SET result='completed' WHERE id=2")
                old,new = db.execute("SELECT * FROM track_times ORDER BY track").fetchall()
                self.assertIsNone(old["queued"])
                self.assertTrue(old["finished"])
                self.assertTrue(new["queued"])
                self.assertEqual(new["finished"], 123)
