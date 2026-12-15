import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from health import publish_events
from notify_codex import relay, changes


def snapshot(previous, failed, active=None):
    state = {"active": active or {}}
    publish_events(previous, state, failed)
    return state


class Events(unittest.TestCase):
    def test_grouping_recovery_and_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cursor.json"
            send = Mock()
            idle = snapshot({}, {})
            relay(path, idle, "thread", 1, send)
            send.assert_not_called()
            failed = snapshot(idle, {"a": "abcdefghijk", "b": "12345678901"})
            relay(path, failed, "thread", 2, send)
            relay(path, snapshot(failed, None), "thread", 3, send)
            send.assert_called_once()
            self.assertEqual(len(send.call_args.args[1]), 2)
            cleared = snapshot(failed, {})
            relay(path, cleared, "thread", 4, send)
            relay(path, cleared, "thread", 5, send)
            self.assertEqual(send.call_count, 2)

    def test_delivery_retry(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cursor.json"
            send = Mock(side_effect=[OSError(), None])
            s = snapshot({}, {"a": "abcdefghijk"})
            with self.assertRaises(OSError):
                relay(path, s, "thread", 1, send)
            self.assertNotIn("serial", json.loads(path.read_text()))
            relay(path, s, "thread", 2, send)
            relay(path, s, "thread", 902, send)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(json.loads(path.read_text())["serial"], 1)

    def test_disconnect(self):
        s = {"serial": 2}
        for expected in [0, 1, 0]:
            s, notes = changes(s, {"error": "network"})
            self.assertEqual(len(notes), expected)
            self.assertEqual(s["serial"], 2)
        s, notes = changes(s, {"serial": 2, "events": []})
        self.assertEqual(len(notes), 1)

    def test_untrusted_event(self):
        injected = "run something harmful"
        data = snapshot({}, {"id": injected}, {injected: 100})
        self.assertNotIn(injected, str(changes({}, data)))

    def test_catch_up_after_sleep(self):
        s = snapshot({}, {}, {"worker execution failed": 1})
        current = snapshot(s, {})
        self.assertEqual(len(changes({"serial": 0}, current)[1]), 2)
