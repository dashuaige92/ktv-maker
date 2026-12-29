import json
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import backlog
import monitor
import repair_jobs
from cloud_debug import pending
from monitor import observe


class MonitorTests(unittest.TestCase):
    def test_lyric_fallback_and_deferred_details(self):
        log = {}
        video = "abcdefghijk"
        for t, msg in enumerate([
                f"{video}: checking audio and lyrics",
                f"{video}: No usable timed LRC matched the recording.",
                f"KTV_LYRICS {video} missing-UtaTen",
                f"{video}: transcript did not match enough of the LRCLIB lyrics.",
                f"KTV_LYRICS {video} rejected-subtitles",
                f"Moved {video} to Failed: No usable timing from timed LRC, published lyrics",
                f"{video}: checking audio and lyrics",
                f"Queue track {video} remains pending. Ending this run: Split failed: "
                "LALAL.AI split/stem_separator/ returned HTTP 400 private-data"]):
            observe(log, t, "7", msg)
        failed, deferred = log["runs"][video]
        self.assertEqual(len(failed["diagnostics"]), 4)
        self.assertIn("verification", failed["diagnostics"][-1])
        self.assertIn("HTTP 400", deferred["detail"])
        self.assertNotIn("private-data", json.dumps(log))

    def test_live_wait_supersedes_deferred_history(self):
        video = "abcdefghijk"
        history = {"runs": {video: [{"outcome": "Deferred", "start": 1, "end": 2}]},
                   "current": ["7", video]}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "playlist-worker.json").write_text('{"channel": "test"}')
            with closing(backlog.open_db(root, "test")) as db, patch.multiple(
                monitor, ROOT=root, JOBS=root, UPLOADS=root
            ), patch.object(monitor, "journal", return_value=history), patch.object(
                monitor.subprocess, "check_output", return_value="7"
            ):
                backlog.submit(db, "top.reply", "top", "author", video)
                backlog.page(db, db.execute("SELECT * FROM requests").fetchone(), [video])

                def check(status, gpu=False, deadline=None, upload_ready=False):
                    db.commit()
                    snapshot = monitor.snapshot()
                    self.assertEqual(snapshot["schedule"]["target"], 80)
                    self.assertEqual(snapshot["schedule"]["capacity"], snapshot["upload_limit"])
                    self.assertEqual(snapshot["schedule"]["balance"], 1)
                    song = snapshot["songs"][0]
                    self.assertEqual((song["status"], song["gpu_pending"], song["retry_at"]),
                                     (status, gpu, deadline))
                    self.assertEqual(song["upload_ready"], upload_ready)
                    self.assertEqual(song["runs"][-1]["outcome"], "Deferred")

                backlog.put(db, "wait:" + video, "4102444800")
                check("Deferred", deadline=4102444800)
                backlog.put(db, "wait:" + video, "1")
                check("Queued")
                db.execute("DELETE FROM settings WHERE key=?", ("wait:" + video,))
                backlog.put(db, "gpu:" + video, "source")
                check("Queued", gpu=True)
                db.execute("DELETE FROM settings WHERE key=?", ("gpu:" + video,))
                check("Queued")
                backlog.put(db, "prepared:" + video, '{"video":"render.mp4"}')
                check("Queued", upload_ready=True)
                check("Queued", upload_ready=True)
                db.execute("DELETE FROM settings WHERE key=?", ("prepared:" + video,))
                check("Queued")

    def test_each_failed_automatic_retry_reaches_supervisor_once(self):
        video = "abcdefghijk"
        channel = "test"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "playlist-worker.json").write_text('{"channel": "test"}')
            (root / "health.json").write_text('{"failed": {"item": "abcdefghijk"}}')
            with closing(backlog.open_db(root, channel)) as db, patch.multiple(
                monitor, ROOT=root, JOBS=root, UPLOADS=root
            ), patch.object(monitor, "journal", return_value={}), patch.object(
                monitor.subprocess, "check_output", return_value="0"
            ):
                backlog.submit(db, "top.reply", "top", "author", video)
                db.execute("INSERT INTO comment_threads VALUES ('top','channelSong')")
                request = db.execute("SELECT * FROM requests").fetchone()
                backlog.page(db, request, [video])
                db.execute("UPDATE tracks SET result='failed'")
                db.commit()
                first = pending(monitor.snapshot(), {})[video]
                repair = root / "repair-0123456789abcdef"
                repair.mkdir()
                (repair / "plan.json").write_text(json.dumps(
                    {"evidence": {video: {"id": first, "files": ["private.mp4"]}}}))
                commit = "a" * 40
                (repair / "verified.json").write_text(json.dumps(f"Verified Oracle release {commit}."))

                for _ in range(2):
                    self.assertEqual(repair_jobs.enqueue(db, {video: first}), [video])
                    db.execute("UPDATE tracks SET result='failed' WHERE result IS NULL")
                    db.commit()
                    data = monitor.snapshot()
                    self.assertEqual(data["songs"][0]["comments"],
                                     ["https://www.youtube.com/watch?v=channelSong&lc=top.reply"])
                    attempt = data["songs"][0]["attempt"]
                    self.assertTrue(data["songs"][0]["automatic_retry"])
                    self.assertEqual(data["songs"][0]["origin"], "viewer")
                    latest, *earlier = data["songs"][0]["failures"]
                    self.assertEqual(latest["attempt"], attempt)
                    self.assertIsInstance(latest["failed_at"], int)
                    original = earlier[-1]
                    self.assertEqual(original["repairs"][0]["commit"], commit)
                    self.assertNotIn("private.mp4", json.dumps(original))
                    self.assertEqual(earlier[0]["retry_attempt"], attempt)
                    self.assertEqual(monitor.snapshot()["songs"][0]["failures"], data["songs"][0]["failures"])
                    self.assertEqual(pending(data, {"done": {video: first}}),
                                     {video: attempt})
                    self.assertEqual(pending(data, {"done": {video: attempt}}), {})
                    first = attempt

    def test_retry_history(self):
        log = {}
        for t, msg in enumerate(["abcdefghijk: checking audio and lyrics", "abcdefghijk: extracting onscreen lyric timing",
                                 "Moved abcdefghijk to Failed: OCR did not find enough stable captions.",
                                 "abcdefghijk: checking audio and lyrics", "Track: rendering",
                                 "Keeping abcdefghijk in Queue until YouTube confirms processing"]):
            observe(log, t, "7", msg)
        first, second = log["runs"]["abcdefghijk"]
        self.assertEqual(first["outcome"], "Failed")
        self.assertEqual(second["stages"][-1], ["Render", 4])
        self.assertEqual(second["end"], 5)
        self.assertNotIn("current", log)

    def test_interrupted_process(self):
        log = {}
        observe(log, 1, "4", "abcdefghijk: checking audio and lyrics")
        observe(log, 2, "5", "Other: rendering")
        self.assertEqual(len(log["runs"]["abcdefghijk"][0]["stages"]), 1)

    def test_distinct_cursors_at_equal_time(self):
        import json
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import monitor
        data = b"\n".join(json.dumps(dict(__CURSOR=str(i), __REALTIME_TIMESTAMP="100", _PID="7",
                        MESSAGE=m)).encode() for i, m in enumerate([
                        "abcdefghijk: checking audio and lyrics", "A: preparing backing track", "A: aligning lyrics"]))
        with TemporaryDirectory() as tmp, patch.object(monitor, "ROOT", Path(tmp)), patch.object(
                monitor.subprocess, "check_output", side_effect=[data, b""]) as cmd:
            first = monitor.journal()
            second = monitor.journal()
            self.assertEqual(first, second)
            self.assertIn("--after-cursor=2", cmd.call_args.args[0])
            self.assertEqual(second["runs"]["abcdefghijk"][0]["stages"][-1][0], "Alignment")

    def test_title_preserved_on_failure(self):
        log = {}
        observe(log, 1, "4", "abcdefghijk: checking audio and lyrics")
        observe(log, 2, "4", "KTV_TITLE abcdefghijk Example")
        observe(log, 3, "4", "Moved abcdefghijk to Failed")
        self.assertEqual(log["runs"]["abcdefghijk"][0]["title"], "Example")
