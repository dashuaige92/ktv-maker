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
