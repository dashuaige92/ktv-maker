import unittest
from health import assess, snapshot


class Health(unittest.TestCase):
    def test_clean_and_holds(self):
        lines = ["9900 Starting ktv-worker.service", "9901 KTV upload limit reached",
                 "9902 Queue track remains pending: exceeds the 10-minute limit",
                 "9903 Finished ktv-worker.service"]
        self.assertFalse(assess(lines, True, None, "success", 20, 10000)[0])
        failures = ["9800 Starting ktv-worker.service", "9801 invalid_grant"]
        self.assertFalse(assess(failures + lines, True, None, "success", 20, 10000)[0])

    def test_stops(self):
        issues, _ = assess(["9980 Playlist worker failed: invalid_grant"], False,
                           None, "exit-code", 3, 10000)
        self.assertEqual(len(issues), 5)
        self.assertIn("authorization failed", issues)
        self.assertFalse(assess([], True, 1800, "success", 20, 10000)[0])
        self.assertTrue(assess([], True, 8000, "success", 20, 10000)[0])

    def test_download_and_recovery(self):
        lines = ["9900 Starting ktv-worker.service",
                 "9901 Queue track remains pending. Ending this run: not a bot",
                 "9902 Finished ktv-worker.service"]
        issues, last = assess(lines, True, None, "success", 20, 10000)
        self.assertIn("source download blocked", issues)
        first = snapshot({}, issues, 10000, last, 20)
        repeat = snapshot(first, issues, 10100, last, 20)
        self.assertEqual(first["active"], repeat["active"])
        self.assertEqual(len(repeat["history"]), 1)
        recovered = snapshot(repeat, set(), 10200, last, 20)
        self.assertFalse(recovered["active"])
        self.assertEqual(len(recovered["history"]), 2)

    def test_inbox(self):
        from check_cloud import changes
        self.assertEqual(changes({"disk": 1}, {"disk": 1})["new"], [])
        self.assertEqual(changes({"disk": 1}, {"disk": 2})["new"], ["disk"])
        self.assertEqual(changes({"disk": 1}, {})["cleared"], ["disk"])
