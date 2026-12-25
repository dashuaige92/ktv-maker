from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import backlog
import scheduling
import upload


class Scheduling(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        uploads = patch.object(upload, "UPLOADS", self.root)
        uploads.start()
        self.addCleanup(uploads.stop)
        self.now = 1800000000
        self.config = dict(channel="owner")

    def record(self, key, stamp, video=None):
        (self.root / f"owner-{key}.json").write_text(json.dumps(
            dict(video_id=video or str(key), uploaded_at=stamp)))

    def plan(self, elapsed=0):
        with closing(backlog.open_db(self.root, "owner")) as db:
            return scheduling.schedule(db, backlog.Meter(db, self.config.get("daily_units", 8500)),
                                       self.config, self.now+elapsed)

    def test_surge_replay_and_idle(self):
        for i, minute in enumerate((0, 5, 8, 12)):
            self.record(i, self.now+60*minute)
        self.record("duplicate", self.now+721, "3")
        plan = self.plan(721)
        self.assertEqual((plan["uploads"], plan["balance"], plan["next_at"]),
                         (4, -3, self.now+72*60))
        self.assertTrue(plan["single"])
        self.assertFalse(self.plan(72*60-1)["background"])
        self.assertTrue(self.plan(72*60)["background"])
        self.assertEqual(self.plan(2*86400)["balance"], 1)

    def test_rolling_limit_and_uncertain_put(self):
        for i in range(100):
            self.record(i, self.now-86400+i+1)
        self.assertFalse(self.plan()["single"])
        self.assertTrue(self.plan(1)["single"])
        self.assertEqual(self.plan(1)["expires"], self.now+2)
        (self.root / "owner-pending.json").write_text(json.dumps(dict(final_chunk_at=self.now)))
        self.assertFalse(self.plan(1)["single"])

    def test_budget_floor_and_call_reserve(self):
        self.config["daily_units"] = 3709
        self.assertEqual(self.plan()["reason"], "Viewer API reserve")
        self.assertTrue(self.plan()["single"])
        self.config["daily_units"] = 3710
        self.assertTrue(self.plan()["background"])
        with patch.object(upload, "inserts_left", return_value=20):
            self.assertFalse(self.plan()["background"])
            self.assertTrue(self.plan()["single"])
        with patch.object(upload, "inserts_left", return_value=0):
            self.assertFalse(self.plan()["single"])

    def test_initiation_counter_charges_failure_and_stops_before_post(self):
        video = self.root / "test.mp4"
        video.write_bytes(b"test")
        session = Mock()
        session.post.side_effect = OSError("lost response")
        with patch.object(upload, "INSERT_LIMIT", 1):
            with self.assertRaises(OSError):
                upload.upload_video(session, video, "owner", {}, self.root)
            with self.assertRaisesRegex(ValueError, "initiation budget"):
                upload.upload_video(session, video, "other", {}, self.root)
            session.post.assert_called_once()
            self.assertEqual(upload.inserts_left(self.root, "another day"), 1)

    def test_retry_expiry_backoff_and_recovery(self):
        def reject(elapsed):
            with closing(backlog.open_db(self.root, "owner")) as db, patch(
                    "scheduling.time.time", return_value=self.now+elapsed):
                scheduling.reject(db, "owner")
        self.record(0, self.now-86400+600)
        reject(0)
        self.assertEqual(self.plan()["pause"], self.now+660)
        self.assertTrue(self.plan(660)["single"])
        reject(660)
        self.assertEqual(self.plan(660)["pause"], self.now+1260)
        self.record(1, self.now+1300)
        with closing(backlog.open_db(self.root, "owner")) as db:
            self.assertEqual(scheduling.failures(db, upload.upload_times("owner")), 0)

    def test_learned_limit_recovers_with_successful_uploads(self):
        for i in range(70):
            self.record(i, self.now-86400+60+i*1100)
        with closing(backlog.open_db(self.root, "owner")) as db:
            for elapsed in (0, 300):
                with patch("scheduling.time.time", return_value=self.now+elapsed):
                    scheduling.reject(db, "owner")
        self.assertEqual(self.plan(300)["capacity"], 69)
        self.record("new", self.now+87000)
        self.assertEqual(self.plan(87000)["capacity"], 74)
