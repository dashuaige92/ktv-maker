"""Local, numeric-only usage receipts from ephemeral Codex CLI runs."""
import json
import logging
from pathlib import Path
import subprocess
import time
from collections import Counter

ROOT = Path(__file__).resolve().parent / "work"
FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def completed(stream):
    for line in reversed(stream.splitlines()):
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            return event.get("usage")


def record(role, usage, model=None, root=ROOT):
    if role not in ("translation", "debugger"):
        raise ValueError("Unknown inference role")
    metrics = {k: usage[k] for k in FIELDS if isinstance(usage, dict)
               and type(usage.get(k)) is int and usage[k] >= 0}
    row = dict(at=int(time.time()), role=role, usage=metrics)
    if model in ("gpt-6.2-sol", "gpt-6.2-astra"):
        row["model"] = model
    try:
        with (root / "inference.jsonl").open("a", encoding="utf8") as log:
            log.write(json.dumps(row) + "\n")
    except OSError:
        logging.warning("Unable to save inference counters")


def summary(root=ROOT):
    totals = {r: Counter() for r in ("translation", "debugger")}
    path = root / "inference.jsonl"
    if path.exists():
        with path.open(encoding="utf8") as log:
            for line in log:
                try:
                    row = json.loads(line)
                    if row["at"] < time.time()-86400:
                        continue
                    stats = totals[row["role"]]
                    usage = row["usage"]
                    if not all(type(usage.get(k)) is int for k in FIELDS):
                        stats["unknown"] += 1
                        continue
                    stats["runs"] += 1
                    stats.update({k: usage[k] for k in FIELDS})
                except (ValueError, TypeError, AttributeError, KeyError):
                    continue
    for role, s in totals.items():
        yield (f"{role} 24h: {s['runs']} measured, {s['unknown']} incomplete | "
               f"input {s['input_tokens']:,} (cached {s['cached_input_tokens']:,}), "
               f"output {s['output_tokens']:,}")


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (ValueError, OSError):
        return {}


if __name__ == "__main__":
    print("Revision", subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip())
    units = ["worker.timer", "intake.timer", "debug.timer", "worker.service"]
    states = subprocess.run(["systemctl", "--user", "is-active", *["ktv-"+u for u in units]],
                            capture_output=True, text=True, timeout=10).stdout.splitlines()
    print(" ".join(f"{u}={s}" for u, s in zip(units, states)) or "Service state unavailable")
    d = read(ROOT / "dashboard.json")
    if d:
        print(f"Snapshot {int(time.time()-d['at'])}s old | pending {len(d['pending'])}, "
              f"failed {d['failed']}, uploads {d['uploads']}/{d['upload_limit']}, "
              f"estimated units remaining {d['units']}/{d['limit']}")
    else:
        print("Dashboard unavailable")
    for path in (ROOT / "playlist-jobs").glob("reupload-UC*.json"):
        songs = read(path).get("songs", {})
        counts = Counter(x.get("status", "pending") for x in songs.values())
        print("Catalogue", len(songs), dict(counts))
    print(*summary(), sep="\n")
    week = read(ROOT / "week.json")
    if week:
        print(f"Debugger guard {week['charged']}/{week['limit']} points at last sampling "
              f"({int((time.time()-week['at'])/3600)}h ago). Shared account estimate.")
