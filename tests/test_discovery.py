import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock

import discovery as d


def song(n, category="anime_new"):
    return dict(artist="Artist", title=f"Track {n}", score=n%101, category=category,
                url=f"https://www.youtube.com/watch?v={n:011}")


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        usage = patch("housekeeping.shutil.disk_usage")
        self.disk = usage.start().return_value
        self.disk.total, self.disk.used = 100, 59
        self.addCleanup(usage.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root/"songs.sqlite3"
        self.db = d.open_catalogue(self.file)
        self.addCleanup(self.db.close)

    def test_live_admission(self):
        import backlog as b
        jobs = self.root/"playlist-jobs"
        jobs.mkdir()
        db = b.open_db(jobs, "ch")
        self.addCleanup(db.close)
        d.receive(self.root, dict(version=1, revision=1, songs=[song(i) for i in range(3)]))
        receipt = jobs/"00000000000"/"upload-ch.json"
        receipt.parent.mkdir()
        receipt.touch()

        def admit(ready=True):
            return d.admit(self.root, db, "ch", dict(background=ready))

        self.assertFalse(admit())
        (self.root/"automatic.enabled").touch()
        self.assertFalse(admit(False))
        self.assertTrue(admit())
        self.assertFalse(admit())
        other = b.open_db(jobs, "ch")
        self.addCleanup(other.close)
        item = b.claim(other, 100)
        self.assertEqual(item["video"], "00000000001")
        self.assertTrue(item["bulk"])
        b.finish(other, item, "completed", url="url")
        self.assertFalse(db.execute("SELECT 1 FROM replies").fetchone())
        self.assertTrue(admit())
        self.assertEqual(b.next_track(db, 100)["video"], "00000000002")
        for name, playlist in [("list", True), ("single", False)]:
            b.submit(db, name, "", "viewer", name, playlist)
            row = db.execute("SELECT * FROM requests WHERE comment=?", (name,)).fetchone()
            b.page(db, row, [name])
            self.assertEqual(b.next_track(db, 100)["video"], name)

    def test_deferred_retry_does_not_starve_automatic_queue(self):
        import backlog as b
        db = b.open_db(self.root, "ch")
        self.addCleanup(db.close)
        (self.root/"automatic.enabled").touch()
        d.receive(self.root, dict(version=1, revision=1, songs=[song(1), song(2)]))
        video = "abcdefghijk"

        def admit():
            return d.admit(self.root, db, "ch", dict(background=True), parallel=True)

        with db:
            b.submit(db, "retry:"+video, "", "operator", video, retry=True)
        self.assertFalse(admit())
        with db:
            b.page(db, db.execute("SELECT * FROM requests").fetchone(), [video])
            b.put(db, "wait:"+video, "200")
        with patch("discovery.time.time", return_value=100):
            self.assertTrue(admit())
            self.assertFalse(admit())
            self.assertEqual(b.next_track(db, 100)["video"], "00000000001")
        with db:
            b.put(db, "prepared:00000000001", "{}")
            b.put(db, "prepared:"+video, "{}")
        with patch("discovery.time.time", return_value=200):
            self.assertFalse(admit())
            self.assertEqual(b.next_track(db, 200)["video"], video)

    def test_automatic_buffer_during_pacing(self):
        import backlog as b
        db = b.open_db(self.root, "ch")
        self.addCleanup(db.close)
        (self.root/"automatic.enabled").touch()
        d.receive(self.root, dict(version=1, revision=1, songs=[song(i) for i in range(7)]))
        plan = dict(background=False, prepare=True)
        for i in range(6):
            self.assertTrue(d.admit(self.root, db, "ch", plan))
            item = b.claim(db, 100, preparing=True)
            self.assertEqual(item["video"], f"{i:011}")
            with db:
                b.put(db, "prepared:"+item["video"], "{}")
        self.disk.used = 60
        self.assertFalse(d.admit(self.root, db, "ch", plan))
        self.assertIsNone(b.next_track(db, 100, preparing=True))
        self.assertEqual(b.next_track(db, 100)["video"], "00000000000")

        self.disk.used = 59
        self.assertTrue(d.admit(self.root, db, "ch", plan))

    def test_full_pool_and_budget(self):
        rows = []
        for category, target in d.TARGET.items():
            start = len(rows)
            rows.extend(song(i, category) for i in range(start, start+target+50))
        d.ingest(self.db, rows)
        self.db.executemany("INSERT INTO history VALUES(?)", ((str(i+10000).zfill(11),) for i in range(20000)))
        data = d.snapshot(self.db)
        self.assertEqual(len(data["songs"]),1500)
        self.assertEqual(d.TARGET["vocaloid"], 90)
        self.assertEqual(data["songs"], d.snapshot(self.db)["songs"])
        self.assertEqual(data["songs"][0]["score"],100)
        d.receive(self.root, data)
        summary = d.preview(self.root, set())
        self.assertEqual(summary["counts"], d.TARGET)
        self.assertEqual(len(summary["upcoming"]),10)
        self.assertFalse(any(json.loads(d.context(self.db))["needed"].values()))
        for query in (None,"Artist","00000010000"):
            self.assertLessEqual(len(d.context(self.db,query)),3000)
        self.assertTrue(json.loads(d.context(self.db,"Artist"))["truncated"])
        self.assertTrue(json.loads(d.context(self.db,"00000010000"))["in_history"])

    def test_brief_budget_with_multibyte_titles(self):
        d.ingest(self.db,[dict(song(n),title="春"*170+str(n)) for n in range(30)])
        result = d.brief(self.db,["春","Artist"])
        self.assertLessEqual(len(result),9000)
        self.assertTrue(all(x["truncated"] for x in json.loads(result)["lookups"]))
        with self.assertRaises(ValueError):
            d.brief(self.db,["one","two","three"])

    def test_repeat_and_rollback(self):
        d.ingest(self.db,[song(2),dict(song(3),title=" TRACK  2 "),song(2)])
        with self.assertRaises(ValueError):
            d.ingest(self.db,[song(4),dict(song(5),url="https://example.org")])
        self.assertEqual(len(d.snapshot(self.db)["songs"]),1)
        d.ingest(self.db,[dict(song(2),score=99)])
        self.assertEqual(d.snapshot(self.db)["songs"][0]["score"],99)

    def test_previous_preview_survives(self):
        d.ingest(self.db,[song(1),song(2)])
        first = d.snapshot(self.db)
        d.receive(self.root,first)
        d.receive(self.root,first)
        for bad in (dict(first,revision=1),dict(first,songs=first["songs"]*2),
                    dict(first,version=2)):
            with self.assertRaises(ValueError):
                d.receive(self.root,bad)
        newer = dict(first,revision=first["revision"]+1,songs=[])
        with patch.object(Path,"replace",side_effect=OSError):
            with self.assertRaises(OSError):
                d.receive(self.root,newer)
        self.assertEqual(d.preview(self.root,{"00000000001"})["count"],1)
        d.receive(self.root,newer)
        self.assertEqual(d.preview(self.root,set())["count"],0)

    def test_history(self):
        (self.root/"playlist-worker.json").write_text('{"channel":"test"}')
        jobs = self.root/"playlist-jobs"
        (jobs/"00000000002").mkdir(parents=True)
        (jobs/"00000000002"/"upload-test.json").touch()
        db = sqlite3.connect(jobs/"backlog-test.sqlite3")
        db.executescript("CREATE TABLE tracks(video); INSERT INTO tracks VALUES('00000000001');")
        db.close()
        self.assertEqual(d.known(self.root),{"00000000001","00000000002"})

    @patch("discovery.subprocess.run")
    def test_sync_and_restart(self,run):
        run.side_effect = [Mock(stdout=b'["00000000001"]'),Mock(stdout=b"")]
        d.ingest(self.db,[song(1),song(2)])
        d.sync(self.db,"ubuntu@host","key","hosts")
        self.assertEqual(json.loads(run.call_args.kwargs["input"])["songs"],[song(2)])
        self.db.close()
        reopened = d.open_catalogue(self.file)
        self.addCleanup(reopened.close)
        self.assertEqual(d.snapshot(reopened)["songs"],[song(2)])
