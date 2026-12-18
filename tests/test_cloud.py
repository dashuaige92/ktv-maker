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
    @patch("cloud_debug.check_login")
    @patch("cloud_debug.isolated", return_value=dict(files={}, answer="RETRY NONE"))
    @patch("weekly.weekly", side_effect=[(100, 20), (100, 22)])
    def test_inconclusive_proposal_opens_fresh_round_subject_to_budget(self, sample, isolate, login, status):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps(dict(auth="chatgpt", weekly_runs=1)))
            (root / "dashboard.json").write_text(json.dumps(dict(
                at=cloud_debug.time.time(), songs=[
                    dict(id="abcdefghijk", status="Failed", listed=True, attempt=2)])))
            workspaces = []

            def simulate(server, work, batch, ids, propose):
                workspaces.append(batch)
                propose(root, "test", root / "receipt")
                return "No verified repair proposed."

            with patch.multiple(cloud_debug, ROOT=root, CONFIG=config, STATE=root/"state",
                                repair=simulate):
                cloud_debug.main()
                cloud_debug.main()
            self.assertEqual(workspaces[1], workspaces[0] + "-1")
            isolate.assert_called_once()
            self.assertEqual(status.call_args.args[0], "Weekly run limit")
            self.assertFalse(json.loads((root / "state").read_text()).get("done"))

    @patch("cloud_debug.status")
    @patch("cloud_debug.read", return_value={})
    @patch("cloud_debug.repair")
    def test_no_api_default(self, repair, read, status):
        cloud_debug.main()
        repair.assert_not_called()
        self.assertIn("Off", status.call_args.args[0])

    def test_allow_automatic_retries_and_deduplicate(self):
        data = {"songs":[dict(id="abcdefghijk", status="Failed", listed=True, attempt=2)]}
        self.assertTrue(cloud_debug.pending(data, {}))
        self.assertFalse(cloud_debug.pending(data, {"done":{"abcdefghijk":2}}))
        data["songs"][0]["retry"] = True
        self.assertFalse(cloud_debug.pending(data, {}))
        state = {"done": {"abcdefghijk": 2}}
        data["songs"][0].update(attempt=3, automatic_retry=True)
        self.assertEqual(cloud_debug.pending(data, state), {"abcdefghijk": 3})
        state["done"]["abcdefghijk"] = 3
        self.assertFalse(cloud_debug.pending(data, state))
        data["songs"][0].update(attempt=4, automatic_retry=True)
        self.assertEqual(cloud_debug.pending(data, state), {"abcdefghijk": 4})

    @patch("cloud_debug.subprocess.run")
    def test_debugger_requires_chatgpt(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = b""
        run.return_value.stderr = b"Logged in using API key"
        with self.assertRaises(weekly.QuotaPaused):
            cloud_debug.check_login()
        run.return_value.stderr = b"Logged in using ChatGPT"
        cloud_debug.check_login()
        self.assertIn("ktv-debug", run.call_args.args[0])
        self.assertIn("-i", run.call_args.args[0])

    @patch("cloud_debug.check_login")
    @patch("cloud_debug.isolated")
    @patch("weekly.weekly", side_effect=[(100, 20), (100, 22)])
    def test_subscription_repair_once(self, sample, isolate, login):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps(dict(auth="chatgpt", weekly_runs=30)))
            data = dict(at=cloud_debug.time.time(), songs=[
                dict(id="abcdefghijk", status="Failed", listed=True, attempt=2)])
            (root / "dashboard.json").write_text(json.dumps(data))
            isolate.return_value = dict(files={}, answer="RETRY NONE")
            def simulate(server, work, batch, ids, propose):
                propose(root, "test", root / "receipt")
                return "Verified Oracle release test."
            with patch.multiple(cloud_debug, ROOT=root, CONFIG=config, STATE=root/"state",
                                repair=simulate):
                cloud_debug.main()
                cloud_debug.main()
            self.assertEqual(login.call_count, 2)
            isolate.assert_called_once()
            self.assertEqual(sample.call_args.args[0], cloud_debug.CODEX)
            self.assertEqual(json.loads((root/"week.json").read_text())["charged"], 2)
            self.assertEqual(json.loads((root/"state").read_text())["done"], {"abcdefghijk":2})

    @patch("cloud_debug.status")
    @patch("cloud_debug.read", return_value={"auth":"chatgpt","api_billing_approved":True})
    @patch("cloud_debug.repair")
    def test_conflicting_billing_rejected(self, repair, read, status):
        cloud_debug.main()
        repair.assert_not_called()
        self.assertIn("Off", status.call_args.args[0])
