import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import backlog
from auto_repair import allowed, selection, repair
from repair_jobs import enqueue


class RepairTests(unittest.TestCase):
    def test_scoped(self):
        self.assertTrue(allowed(["lookup.py", "tests/test_new.py"]))
        self.assertFalse(allowed(["upload.py", "tests/test_new.py"]))
        self.assertFalse(allowed(["lookup.py"]))
        self.assertEqual(selection("RETRY NONE", {}), {})
        with self.assertRaises(ValueError):
            selection("RETRY abcdefghijk", {})

    def test_repeated_and_stale(self):
        with tempfile.TemporaryDirectory() as folder:
            db = backlog.open_db(Path(folder), "test")
            with db:
                db.execute("INSERT INTO tracks(id,video,result) VALUES(1,'a','failed')")
            self.assertEqual(enqueue(db, {"a": 1}), ["a"])
            self.assertEqual(enqueue(db, {"a": 1}), [])
            with db:
                db.execute("UPDATE tracks SET result='failed'")
            self.assertEqual(enqueue(db, {"a": 1}), [])
            self.assertEqual(enqueue(db, {"a": 2}), ["a"])
            db.close()

    @patch("auto_repair.oracle")
    def test_no_live_failure(self, remote):
        remote.return_value = {}
        with tempfile.TemporaryDirectory() as folder:
            repair("host", Path(folder), "test", ["abcdefghijk"], None)
            remote.assert_called_once()

    def test_busy_thread(self):
        import notify_codex as relay
        with tempfile.TemporaryDirectory() as folder, patch.object(relay, "WORK", Path(folder)):
            with patch.object(relay, "ask", side_effect=[relay.ThreadBusy(), None]) as send:
                relay.propose("thread", folder, "repair", None)
                self.assertIsNone(send.call_args.args[0])
            relay.dispatch("thread", ["Recovered"], "test", False)
            report = Path(folder) / "codex-delivery-test.report"
            with patch.object(relay, "ask", side_effect=relay.ThreadBusy()):
                relay.flush_reports("thread")
                self.assertTrue(report.exists())
            with patch.object(relay, "ask") as send:
                relay.flush_reports("thread")
                relay.flush_reports("thread")
                send.assert_called_once()

    def test_reconcile_existing_once(self):
        from notify_codex import relay
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state"
            path.write_text('{"serial": 9}')
            current = {"serial": 9, "failed": {"hash": "abcdefghijk"}, "events": []}
            send = Mock()
            relay(path, current, "thread", 1, send)
            relay(path, current, "thread", 2, send)
            send.assert_called_once()

    @patch("auto_repair.oracle")
    @patch("auto_repair.run")
    def test_stop_before_push_if_tests_fail(self, run, remote):
        import json
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "repair-test"
            repo = path / "src"
            (repo / "tests").mkdir(parents=True)
            for name in ["lookup.py", "tests/test_lookup.py"]:
                (repo / name).touch()
            (path / "plan.json").write_text(json.dumps(dict(base="abc", evidence={"a": {"id": 1}})))
            (path / "proposal.txt").write_text("RETRY a")
            run.side_effect = ["abc", "", "lookup.py\ntests/test_lookup.py", "", RuntimeError()]
            with self.assertRaises(RuntimeError):
                repair("host", Path(folder), "test", ["a"], None)
            remote.assert_not_called()
            self.assertTrue(all("push" not in call.args for call in run.call_args_list))
