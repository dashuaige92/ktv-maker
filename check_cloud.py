"""Read the restricted cloud health snapshot. No access to channel credentials."""
import argparse
import json
from pathlib import Path
import subprocess
import time

from filelock import FileLock
from upload import save_json


def fetch(server, identity, hosts, now):
    try:
        output = subprocess.check_output([
            "ssh", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}",
            "-o", "ConnectTimeout=10", "-i", str(identity), "--", server, "status"
        ], timeout=20, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return {"error": "cloud health endpoint unreachable"}
    try:
        state = json.loads(output)
        if abs(now - state["checked_at"]) > 900:
            return {"error": "cloud monitor stale"}
        if isinstance(state["active"], dict):
            return state
    except (ValueError, TypeError, KeyError):
        pass
    return {"error": "cloud monitor status unreadable"}


def check(server, identity, hosts, now):
    state = fetch(server, identity, hosts, now)
    return {state["error"]: 0} if "error" in state else state["active"]


def changes(previous, active):
    return {"new": sorted(k for k, v in active.items() if previous.get(k) != v),
            "cleared": sorted(previous.keys() - active.keys())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server")
    parser.add_argument("--identity", type=Path, default=Path.home()/".ssh/ktv-health")
    parser.add_argument("--hosts", type=Path, default=Path.home()/".ssh/ktv-oracle.pending")
    parser.add_argument("--record", action="store_true", help="Remember reported incidents")
    args = parser.parse_args()
    path = Path(__file__).resolve().parent / "work/cloud-alerts.json"
    with FileLock(str(path) + ".lock", timeout=5):
        current = check(args.server, args.identity, args.hosts, time.time())
        old = json.loads(path.read_text()) if path.is_file() else {}
        print(json.dumps(dict(active=sorted(current), **changes(old, current))))
        if args.record:
            save_json(path, json.dumps(current))
