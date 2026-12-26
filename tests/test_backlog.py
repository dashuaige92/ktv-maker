from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
import upload
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import backlog as b
import playlist_worker as w


def comment(key, text, author):
    date = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    return {"id": key, "snippet": {"textOriginal": text, "authorChannelId": {"value": author},
                                   "publishedAt": date}}


class FakeAPI:
    def __init__(self, videos):
        self.videos = videos
        self.inputs = []
        self.likes = []
        self.sent = []
        self.pages = []
        self.failed = []
        self.crash = False

    def request(self, method, url, params, **kw):
        resource = url.split("/")[-1]
        payload = kw.get("json", {})
        data = {}
        code = 200
        if resource == "channels":
            data["items"] = [{"id": "owner", "snippet": {"title": "test"}}]
        elif resource == "commentThreads":
            data["items"] = [{"snippet": {"videoId": "channelSong", "topLevelComment": entry,
                                          "totalReplyCount": 0}} for entry in self.inputs]
        elif resource == "comments":
            if method == "GET":
                data["items"] = [comment(str(i), body, "owner") for i, (p, body) in
                                 enumerate(self.sent) if p == params["parentId"]]
            elif method == "PUT":
                self.likes.append(payload["id"])
            elif method == "POST":
                snippet = payload["snippet"]
                self.sent.append((snippet["parentId"], snippet["textOriginal"]))
                if self.crash:
                    raise OSError("response lost")
        elif resource == "videos":
            data["items"] = [{"id": v, "snippet": {"channelId": "owner"},
                              "processingDetails": {"processingStatus": "succeeded"},
                              "status": {"privacyStatus": "public", "uploadStatus": "processed"}}
                             for v in params["id"].split(",")]
        elif resource == "playlists":
            assert params["id"] in {"PLfixture", "failure"}
            data["items"] = [{"id": params["id"], "status": {"privacyStatus": "public"},
                              "snippet": {"channelId": "owner"}}]
        elif resource == "playlistItems" and params.get("playlistId") == "PLfixture":
            assert method == "GET"
            i = int(params.get("pageToken", 0))
            self.pages.append(i)
            data["items"] = [{"contentDetails": {"videoId": v}} for v in self.videos[i:i+50]]
            if i+50 < len(self.videos):
                data["nextPageToken"] = str(i+50)
        elif resource == "playlistItems" and method == "GET":
            assert params["playlistId"] == "failure"
            data["items"] = [{"id": v, "contentDetails": {"videoId": v}} for v in self.failed]
        elif resource == "playlistItems" and method == "POST":
            assert payload["snippet"]["playlistId"] == "failure"
            data["id"] = payload["snippet"]["resourceId"]["videoId"]
            self.failed.append(data["id"])
        elif resource == "playlistItems" and method == "DELETE":
            self.failed.remove(params["id"])
            code = 204
        else:
            raise AssertionError((method, resource))
        return SimpleNamespace(status_code=code, json=lambda: data)


class BacklogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(channel="owner", failed="failure", requests="requests", queue="queue",
                           completed="completed", flagged="flagged")
        self.ids = [str(i).zfill(11) for i in range(260)]
        self.api = FakeAPI(self.ids)
        self.api.inputs = [comment("a", "https://music.youtube.com/playlist?list=PLfixture", "one")]
        self.calls = []
        self.uploads = 0
        self.day = 0
        for obj, name, fake in [
            (w.batch, "JOBS", self.root), (w.batch, "process", self.process),
            (w.housekeeping, "ready", lambda root: True),
            # Simulate evenly spaced completions for the intake and rotation tests.
            (upload, "UPLOADS", self.root / "uploads"),
            (upload, "upload_times", lambda c: [time.time()-1080*min(i, 79)-1
                                                for i in range(self.uploads, 0, -1)]),
            (b.Meter, "day", lambda meter: str(self.day))
        ]:
            handle = patch.object(obj, name, fake)
            handle.start()
            self.addCleanup(handle.stop)

    def test_scan_recovers_old_thread_without_resubmitting(self):
        with closing(b.open_db(self.root, "owner")) as db:
            b.submit(db, "old", "old", "one", self.ids[0])
            old = comment("old", "old request", "one")
            old["snippet"]["publishedAt"] = "2020-01-01T00:00:00Z"
            self.api.inputs.append(old)
            for _ in range(2):
                w.scan(self.api, "owner", db)
                self.assertEqual(dict(db.execute("SELECT * FROM comment_threads")),
                                 {"old": "channelSong", "a": "channelSong"})
                self.assertEqual(db.execute("SELECT count(*) FROM requests").fetchone()[0], 2)

    def process(self, v, *args):
        self.calls.append(v)
        self.uploads += 1
        return {"url": "https://youtu.be/" + v}

    def db(self):
        return closing(b.open_db(self.root, "owner"))

    def cycle(self):
        w.run_cycle(self.api, self.config, {})

    def test_deferred_retry_then_pause_and_resume(self):
        jobs = self.root / "jobs"
        video = self.ids[0]
        (jobs / video).mkdir(parents=True)
        (self.root / "debug-status.json").write_text('{"resume_at":2000}')
        with patch.object(w.batch, "JOBS", jobs), self.db() as db:
            b.submit(db, "request", "", "author", video)
            b.page(db, db.execute("SELECT * FROM requests").fetchone(), [video])
            item = b.claim(db, 100)
            with db:
                w.defer_track(db, item, "owner", 100)
            self.assertIsNone(b.next_track(db, 399))
        with patch.object(w.batch, "JOBS", jobs), self.db() as db:
            item = b.claim(db, 400)
            w.defer_track(db, item, "owner", 400)
            self.assertIsNone(b.next_track(db, 1999))
            self.assertEqual(b.next_track(db, 2001)["video"], video)
            w.defer_track(db, item, "owner", 2001)
            self.assertEqual(b.get(db, "wait:" + video), "2301")
            (jobs / video / "upload-owner.json").write_text("{}")
            w.defer_track(db, item, "owner", 500)
            self.assertEqual(b.get(db, "wait:" + video), "800")

    def test_cover_credit_is_sent_once_after_confirmation(self):
        video = self.ids[0]
        self.api.inputs = [comment("a", "https://youtu.be/" + video, "one")]
        receipt = {"url": "https://youtu.be/" + video, "cover_lyric_credit": "Original Artist"}
        with patch.object(w.batch, "process", return_value=receipt) as process:
            self.cycle()
            self.cycle()
        process.assert_called_once()
        replies = [body for parent, body in self.api.sent if parent == "a" and "is ready!" in body]
        self.assertEqual(len(replies), 1)
        self.assertIn("We used lyrics credited to Original Artist and timed them to your cover.", replies[0])

    def test_daily_sources(self):
        with self.db() as db:
            m = b.Meter(db, 100)
            m.charge(50, "Replies")
            with self.assertRaises(b.BudgetReached):
                m.charge(51, "Rejected")
        with self.db() as db:
            m = b.Meter(db, 100)
            self.assertEqual(m.breakdown(), {"Replies":50})
            self.day += 1
            self.assertEqual(m.breakdown(), {})
        self.cycle()
        with self.db() as db:
            m = b.Meter(db)
            self.assertEqual(m.breakdown()["Comment likes"],50)
            self.assertEqual(sum(m.breakdown().values()), m.limit-m.remaining())

    def test_large_list_and_fairness(self):
        self.api.videos = self.ids + [self.ids[0]]
        self.cycle()
        self.api.inputs.append(comment("b", "https://youtu.be/otherSong01", "two"))
        self.cycle()
        self.assertEqual(self.calls[3], "otherSong01")
        for _ in range(26):
            self.cycle()
        self.assertEqual(len(self.calls), 80)
        self.cycle()
        self.assertEqual(len(self.calls), 80)
        for _ in range(5):
            self.day += 1
            self.uploads = 0
            for _ in range(17):
                self.cycle()
        self.assertEqual([v for v in self.calls if v != "otherSong01"], self.ids)
        self.assertEqual(self.api.pages, [0, 50, 100, 150, 200, 250])
        self.assertEqual(self.api.likes, ["a", "b"])
        replies = [msg for parent, msg in self.api.sent if parent == "a"]
        self.assertEqual(len(replies), 12)
        self.assertIn("260 unique", replies[0])
        self.assertIn("260/260", replies[-1])
        self.assertEqual(sum(msg.count("https://youtu.be/") for msg in replies), 260)
        self.assertTrue(any(p == "b" and "otherSong01" in msg for p, msg in self.api.sent))

    def test_single_priority_and_rotation_survive_restart(self):
        with self.db() as db:
            for i in range(2):
                with db:
                    b.submit(db, str(i), "", "one", str(i), True)
                b.page(db, db.execute("SELECT * FROM requests ORDER BY id DESC").fetchone(),
                       [f"{i}-{n}" for n in range(4)])
            for i in range(6):
                with db:
                    b.submit(db, f"s{i}", "", "one", f"s{i}")
                b.page(db, db.execute("SELECT * FROM requests ORDER BY id DESC").fetchone(), [f"s{i}"])
        order = []
        for _ in range(10):
            with self.db() as db:
                item = b.claim(db, 100)
                order.append(item["video"])
                b.finish(db, item, "completed")
        self.assertEqual(order, ["s0","s1","s2","s3","s4","s5","0-0","1-0","0-1","1-1"])

    def test_three_places_include_waits_and_promote_after_completion(self):
        with self.db() as db:
            for i in range(5):
                video = self.ids[i]
                b.submit(db, str(i), "", "viewer" if i < 4 else "other", video)
                b.page(db, db.execute("SELECT * FROM requests ORDER BY id DESC").fetchone(), [video])
            first = b.next_track(db, 100)
            with db:
                for video in self.ids[:3]:
                    b.put(db, "gpu:" + video, "waiting")
            other = b.next_track(db, 100)
            self.assertEqual(other["video"], self.ids[4])
            b.finish(db, other, "completed")
            self.assertTrue(b.next_track(db, 100)["bulk"])
            b.finish(db, first, "completed")
        with self.db() as db:
            self.assertFalse(b.next_track(db, 100)["bulk"])

    def render(self, video, args, override, job):
        self.assertTrue(args.prepare_only)
        self.calls.append(video)
        path = job / "render.mp4"
        path.write_bytes(video.encode())
        return dict(id=video, video=str(path), upload_title=video, title=video, privacy=args.privacy,
                    sha256=w.batch.file_digest(path).hex())

    def test_reclaim_interrupted_preparation_and_discard_damaged_render(self):
        w.run_cycle(self.api, self.config, {}, "intake")
        with self.db() as db:
            b.claim(db, int(time.time()), preparing=True, parallel=True, owner="secondary_track")
        with patch.object(w.batch, "process", self.render), patch.object(w.batch, "publish") as pub:
            w.run_cycle(self.api, self.config, {}, "secondary")
            (self.root / self.ids[0] / "render.mp4").write_bytes(b"damaged")
            w.run_cycle(self.api, self.config, {}, "publish")
            pub.assert_not_called()
            w.run_cycle(self.api, self.config, {}, "prepare")
            self.assertEqual(self.calls, [self.ids[0]] * 2)

    def test_parallel_preparation_and_paced_publication(self):
        def cycle(role):
            w.run_cycle(self.api, self.config, {}, role)

        def overlap(video, *args):
            if video == self.ids[0]:
                cycle("secondary")
                cycle("publish")
                publish.assert_not_called()
            return self.render(video, *args)

        stamps = [time.time()]
        with patch.object(upload, "upload_times", return_value=stamps), patch.object(
                w.batch, "process", overlap), patch.object(w.batch, "publish",
                side_effect=lambda r, t, c: dict(r, url="https://youtu.be/" + t)) as publish:
            cycle("intake")
            cycle("prepare")
            self.assertEqual(self.calls, [self.ids[1], self.ids[0]])
            cycle("publish")
            publish.assert_not_called()
            stamps.clear()
            cycle("publish")
            publish.assert_called_once()
            with self.db() as db:
                self.assertEqual(b.buffered(db), 1)
                self.assertFalse(b.busy_tracks(db))
            self.assertEqual(len(self.calls), 2)

    def test_paced_playlist_yields_to_single_then_waits(self):
        stamps, published = [], []
        def publish(record, title, channel):
            stamps.append(time.time())
            published.append(title)
            return dict(record, url="https://youtu.be/" + title)
        with patch.object(upload, "upload_times", return_value=stamps), patch.object(
                w.batch, "process", self.render), patch.object(w.batch, "publish", publish):
            self.cycle()
            self.api.inputs.append(comment("b", "https://youtu.be/otherSong01", "two"))
            self.cycle()
            self.cycle()
            self.assertEqual(published, [self.ids[0], "otherSong01"])
            self.assertEqual(self.calls, [self.ids[0], self.ids[1], "otherSong01", self.ids[2], self.ids[3]])
            with self.db() as db:
                self.assertEqual(b.buffered(db), 3)
            stamps[:] = [time.time()-1100]
            self.cycle()
            self.assertEqual(published[-1], self.ids[1])
            self.assertEqual(self.calls.count(self.ids[1]), 1)

    def test_viewer_arrives_during_render(self):
        def interrupt(video, *args):
            with self.db() as db:
                b.submit(db, "late", "", "viewer", "otherSong01")
                b.page(db, db.execute("SELECT * FROM requests WHERE comment='late'").fetchone(),
                       ["otherSong01"])
            return self.render(video, *args)
        with patch.object(w.batch, "process", interrupt), patch.object(w.batch, "publish") as publish:
            self.cycle()
            publish.assert_not_called()
        with self.db() as db:
            self.assertEqual(b.next_track(db, int(time.time()))["video"], "otherSong01")
            self.assertEqual(b.buffered(db), 1)

    def test_channel_limit_stops_new_work(self):
        with patch.object(w.batch, "process", side_effect=ValueError("uploadLimitExceeded")) as proc:
            self.cycle()
            self.cycle()
            proc.assert_called_once()
        with self.db() as db:
            self.assertIsNone(b.get(db, "processing_track"))
            self.assertTrue(b.get(db, "channel_pause"))

    def test_resume_partial_snapshot(self):
        with self.db() as db:
            with db:
                b.submit(db, "a", "a", "one", "PLfixture", True)
            with self.assertRaises(b.BudgetReached):
                w.expand(w.AccountedSession(self.api, b.Meter(db, 3)), db, self.config)
            self.assertEqual(db.execute("SELECT count(*) FROM tracks").fetchone()[0], 100)
            self.assertIsNone(b.next_track(db, 0))
        self.cycle()
        self.assertEqual(self.api.pages, [0, 50, 100, 150, 200, 250])
        self.assertEqual(len(self.calls), 3)

    def test_ordinary_request_quota_and_restart(self):
        self.api.inputs = [comment("b", "youtube.com/watch?v=otherSong01&list=PLfixture", "two")]
        self.config["daily_units"] = 1610
        self.cycle()
        self.assertFalse(self.calls or self.api.likes or self.api.pages)
        self.day += 1
        self.config["daily_units"] = 8500
        self.api.crash = True
        with self.assertRaises(OSError):
            self.cycle()
        self.api.crash = False
        self.cycle()
        self.assertEqual(self.calls, ["otherSong01"])
        self.assertEqual(len(self.api.sent), 1)

    def test_failed_retry(self):
        self.api.inputs = [comment("b", "youtu.be/otherSong01", "two")]
        with patch.object(w.batch, "process", side_effect=w.batch.LyricsNeeded("test")):
            self.cycle()
        self.assertEqual(self.api.failed, ["otherSong01"])
        with self.db() as db:
            b.retry_failed(db, "otherSong01")
            b.retry_failed(db, "otherSong01")
        self.cycle()
        self.assertEqual(self.calls, ["otherSong01"])
        self.assertEqual(self.api.failed, [])

    def test_links(self):
        text = ("youtube.com/playlist?list=RD123 music.youtube.com/playlist?list=UL123 "
                "https://example.org/playlist?list=PLbad youtube.com/playlist?list=PLfixture "
                "https://m.youtube.com/watch?v=otherSong01&list=PLfixture")
        self.assertEqual(list(w.request_links(text)), [("PLfixture", True), ("otherSong01", False)])


    def test_1051_and_transient_error(self):
        self.api.videos = [str(i).zfill(11) for i in range(1051)]
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.api.pages), 20)
        self.assertFalse(self.calls or self.api.likes)
        with patch.object(w.batch, "process", side_effect=ValueError("provider offline")) as proc:
            self.cycle()
            proc.assert_called_once()
        self.assertEqual(len(self.api.pages), 22)
        self.assertEqual(len(self.api.sent), 1)
        self.cycle()
        self.assertEqual(self.calls[0], self.ids[1])
        with self.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tracks").fetchone()[0], 1051)
            self.assertIsNone(db.execute("SELECT result FROM tracks WHERE video=?", (self.ids[0],)).fetchone()[0])

    def test_quota_403(self):
        error = SimpleNamespace(status_code=403, text="quotaExceeded")
        with patch.object(self.api, "request", return_value=error) as http:
            self.cycle()
            self.cycle()
            self.assertEqual(http.call_count, 1)
        self.assertFalse(self.calls)
        self.day += 1
        self.cycle()
        self.assertEqual(len(self.calls), 3)

    def test_large_ordinary_burst(self):
        self.api.inputs = [comment("bulk", " ".join("https://youtu.be/" + v for v in self.ids[:101]), "a")]
        self.uploads = 80
        for _ in range(3):
            self.cycle()
        with self.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tracks").fetchone()[0], 101)
        self.assertEqual(self.api.likes, ["bulk"])
        self.assertFalse(self.calls or self.api.pages)

    def test_independent_intake_while_processing(self):
        from filelock import FileLock
        with FileLock(str(self.root / "playlist-worker.lock")):
            w.run_cycle(self.api, self.config, {}, "intake")
            self.assertFalse(self.calls)
            self.assertEqual(self.api.likes, ["a"])
        self.api.inputs.append(comment("b", "https://youtu.be/otherSong01", "two"))
        w.run_cycle(self.api, self.config, {}, "process")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.api.likes, ["a"])
        with FileLock(str(self.root / "playlist-worker.lock")):
            w.run_cycle(self.api, self.config, {}, "intake")
        self.assertEqual(self.api.likes, ["a", "b"])
        self.assertEqual(len(self.calls), 3)
