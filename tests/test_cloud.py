import io
import json
import runpy
import subprocess
import tarfile
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import weekly
import cloud_debug
import monitor


class Budget(unittest.TestCase):
    @patch("cloud_debug.check_login")
    @patch("weekly.weekly", return_value=(100, 20))
    def test_conversations_survive_interruption_and_retry(self, sample, login):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps(dict(auth="chatgpt", weekly_runs=2)))
            videos = {"abcdefghijk": 2, "12345678901": 3}
            (root / "dashboard.json").write_text(json.dumps(dict(
                at=cloud_debug.time.time(), songs=[
                    dict(id=video, status="Failed", listed=True, attempt=attempt)
                    for video, attempt in videos.items()])))

            def simulate(server, work, batch, ids, propose):
                folder = work / ("repair-" + batch)
                folder.mkdir(exist_ok=True)
                (folder / "plan.json").write_text(json.dumps(dict(
                    evidence={video: {"id": videos[video]} for video in ids})))
                propose(root, 'Instructions\nLive Oracle evidence follows.\n{"private":"evidence"}',
                        folder / "proposal.txt")
                return "No verified repair proposed."

            output = dict(files={}, answer="RETRY NONE", messages=["Investigating", "RETRY NONE"])
            interrupted = dict(output, messages=["Investigating"], interrupted=True)
            with patch.multiple(cloud_debug, ROOT=root, CONFIG=config, STATE=root / "cloud-state.json",
                                repair=simulate), patch.object(cloud_debug, "isolated",
                                side_effect=[interrupted, output]), patch.object(monitor, "ROOT", root):
                with self.assertRaisesRegex(RuntimeError, "Codex invocation interrupted"):
                    cloud_debug.main()
                self.assertEqual(list(root.glob("repair-*/proposal.txt")), [])
                cloud_debug.main()
                history = monitor.repair_history()
            self.assertEqual(set(history), set(videos.items()))
            self.assertNotIn("Investigating", json.dumps(list(history.values())))
            with patch.object(monitor, "ROOT", root):
                for repairs in history.values():
                    first, second = [monitor.conversation_data(call["key"])
                                     for call in repairs[0]["conversations"]]
                    self.assertEqual(first["status"], "Invocation interrupted")
                    self.assertEqual(first["messages"], ["Investigating"])
                    self.assertEqual(second["messages"], output["messages"])
                    self.assertIn('{"private":"evidence"}', second["prompt"])
                    self.assertGreaterEqual(second["finished_at"], second["started_at"])

    @patch("tarfile.TarFile.extractall")
    def test_full_cli_messages_and_timeout(self, extract):
        payload = io.BytesIO()
        payload.write(b'"Oracle WORK_FOLDER"\n')
        with tarfile.open(fileobj=payload, mode="w"):
            pass
        messages = ["message " + str(n) for n in range(10)] + ["x" * 10000]
        events = [dict(type="item.completed", item=dict(type="agent_message", text=text))
                  for text in messages]
        events.insert(1, dict(type="item.completed", item=dict(type="command_execution", command="test")))
        stdout = "\n".join(json.dumps(event) for event in events)
        for timeout in (False, True):
            payload.seek(0)
            with patch("sys.stdin") as stdin, patch("sys.stdout", new_callable=io.StringIO) as output, \
                    patch("subprocess.run") as run:
                stdin.buffer = payload
                if timeout:
                    run.side_effect = subprocess.TimeoutExpired("codex", 1500, output=stdout.encode())
                    with self.assertRaises(SystemExit):
                        runpy.run_path("isolated_debug.py")
                else:
                    run.return_value = subprocess.CompletedProcess([], 0, stdout)
                    runpy.run_path("isolated_debug.py")
                result = json.loads(output.getvalue())
                self.assertEqual(result["prompt"], run.call_args.kwargs["input"])
                self.assertEqual(result.get("interrupted", False), timeout)
                self.assertEqual(result["messages"][1]["role"], "command_execution")
                self.assertEqual([m["text"] for m in result["messages"] if m["role"] == "Codex"], messages)

    def test_proposal_only_and_restricted_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "ROOT", Path(tmp)):
            folder = Path(tmp) / "repair-0123456789abcdef-2"
            folder.mkdir()
            self.assertEqual(monitor.conversation_index(folder), [])
            reply = "Long reply " * 1000
            (folder / "proposal.txt").write_text(reply)
            call, = monitor.conversation_index(folder)
            self.assertEqual(monitor.conversation_data(call["key"])["messages"], [reply])
            self.assertFalse(monitor.conversation_data(folder.name + "/plan.json"))
            self.assertFalse(monitor.conversation_data("../proposal.txt"))

    def test_windows_archive_is_read_only_history(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "ROOT", Path(tmp)):
            self.assertFalse(monitor.conversation_data("windows-reply"))
            receipt = dict(at=1, verified=2, attempts={"song": 7}, commit="a"*40, reply="Saved")
            (Path(tmp) / "windows-reply.json").write_text(json.dumps(receipt))
            for _ in range(2):
                repair, = monitor.repair_history()[("song", 7)]
                call, = repair["conversations"]
                self.assertEqual(monitor.conversation_data(call["key"])["messages"], ["Saved"])
                self.assertFalse(list(Path(tmp).glob("repair-*")))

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
            self.assertEqual(len(workspaces), 1)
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
