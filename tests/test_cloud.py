import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import weekly
import cloud_debug


class Budget(unittest.TestCase):
    def test_running_account_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(weekly, "weekly") as sample:
            path = Path(tmp) / "quota.json"
            sample.side_effect = [(100, 10), (100, 12), (100, 40), (100, 68), (100, 69), (200, 0), (200, 1)]
            for _ in range(2):
                with weekly.guard(path, "exe"):
                    pass
            with self.assertRaises(weekly.QuotaPaused):
                with weekly.guard(path, "exe"):
                    self.fail()
            self.assertEqual(json.loads(path.read_text())["charged"], 30)
            with weekly.guard(path, "exe"):
                pass
            self.assertEqual(json.loads(path.read_text())["charged"], 1)

    def test_interrupted_runner(self):
        self.assertEqual(weekly.account(dict(before=11,reset=100,charged=5),100,14)["charged"],8)

    @patch("cloud_debug.status")
    @patch("cloud_debug.read", return_value={})
    @patch("cloud_debug.repair")
    def test_no_api_default(self, repair, read, status):
        cloud_debug.main()
        repair.assert_not_called()
        self.assertIn("Off", status.call_args.args[0])

    def test_exclude_retries_and_existing(self):
        data = {"songs":[dict(id="abcdefghijk", status="Failed", listed=True, attempt=2)]}
        self.assertTrue(cloud_debug.pending(data, {}))
        self.assertFalse(cloud_debug.pending(data, {"done":{"abcdefghijk":2}}))
        data["songs"][0]["retry"] = True
        self.assertFalse(cloud_debug.pending(data, {}))
