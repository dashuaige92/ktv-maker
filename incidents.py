"""Publish only changed, sanitized operational records through a single-repo deploy key."""
import json
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone
from monitor import read, ID
from upload import save_json


def reports(data):
    result = {}
    for song in data["songs"]:
        v = song["id"]
        if not (song["past"] or song["status"] == "Failed" or song.get("retry")):
            continue
        rows = []
        for run in song["runs"][-10:]:
            if "end" not in run:
                continue
            stamp = datetime.fromtimestamp(run["start"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            times = []
            for i, (label, t) in enumerate(run["stages"]):
                end = run["stages"][i+1][1] if i+1 < len(run["stages"]) else run["end"]
                times.append(f"{label} {round(end-t)}s")
            rows.append(f"- {stamp} · {run['outcome']} · {', '.join(times)} {run.get('detail','')}")
        url = song.get("url") or ""
        result[v] = dict(title=song["title"], status=song["status"], attempt=song.get("attempt", 0),
                         reason=song.get("reason") or next(iter(song["past"]), "Recorded failure"),
                         repair=song.get("fix") or "No repair recorded yet.", history="\n".join(rows),
                         upload=url if re.fullmatch(r"https://(?:youtu\.be/|www\.youtube\.com/watch\?v=)"+ID,url) else "")
    return result


def main():
    folder = Path.home() / "ktv-ops"
    path = folder / "incidents.json"
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=folder, timeout=45, text=True).strip()
    data = reports(read(Path("work/dashboard.json")))
    if data != read(path):
        save_json(path, json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    if git("status", "--porcelain", "--", "incidents.json"):
        git("add", "incidents.json")
        git("commit", "-m", "Refresh song incident status", "--", "incidents.json")
    if git("rev-list", "--count", "origin/main..HEAD") != "0":
        git("push", "origin", "HEAD:main")


if __name__ == "__main__":
    main()
