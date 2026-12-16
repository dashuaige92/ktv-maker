"""Read-only loopback monitor. Store stage boundaries, never raw command output."""
import json
import re
import sqlite3
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from contextlib import closing
from backlog import Meter
from upload import DAILY_UPLOAD_LIMIT, recent_uploads, save_json

ROOT = Path("work")
JOBS = ROOT / "playlist-jobs"
ID = r"[a-zA-Z0-9_-]{11}"
STAGES = {"preparing backing track": "Backing", "aligning lyrics": "Alignment",
          "rendering": "Render", "uploading as public": "Upload", "uploading as private": "Upload",
          "uploading as unlisted": "Upload"}


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def observe(log, t, pid, msg):
    runs = log.setdefault("runs", {})
    started = re.fullmatch(f"({ID}): checking audio and lyrics", msg)
    if started:
        video = started[1]
        log["current"] = [pid, video]
        runs.setdefault(video, []).append(dict(start=t, stages=[["Source & lyrics", t]]))
        return
    if "current" not in log or log["current"][0] != pid:
        return
    video = log["current"][1]
    run = runs[video][-1]
    name, _, step = msg.rpartition(": ")
    if msg.startswith("KTV_TITLE " + video + " "):
        run["title"] = msg.split(" ", 2)[2][:180]
    elif step in STAGES:
        run["title"] = name[:180]
        run["stages"].append([STAGES[step], t])
    elif msg.startswith(video + ": extracting onscreen lyric timing"):
        run["stages"].append(["Lyric OCR", t])
    elif msg.startswith(video + ": estimating "):
        run["stages"].append(["Transcription", t])
    elif msg.startswith("KTV_STAGE " + video + " "):
        label = msg.split(" ", 2)[2][:40]
        if label == "Source" and len(run["stages"]) == 1:
            run["stages"][0][0] = label
        elif label == "Artwork" and run["stages"][-1][0] == "Render":
            run["stages"][-1][0] = label
        else:
            run["stages"].append([label, t])
    elif msg.startswith("Checking stretched regions for acoustic repeats"):
        run["stages"].append(["Repeat check", t])
    elif "Processing audio with duration" in msg:
        run["stages"].append(["Vocal analysis", t])
    elif any(k in msg for k in (f"Keeping {video} in Queue", f"Completed {video}:",
                                 f"Moved {video} to Failed", f"Queue track {video} remains pending")):
        run["end"] = t
        run["outcome"] = ("Failed" if "to Failed" in msg else "Deferred" if "remains pending" in msg
                          else "Uploaded")
        if "OCR did not find enough stable captions" in msg:
            run["detail"] = "OCR found too few stable captions after lyric lookup failed."
        log.pop("current")


def journal():
    path = ROOT / "stage-history-v2.json"
    log = read(path)
    args = ["journalctl", "--user", "-u", "ktv-worker.service", "-o", "json", "--no-pager",
            "--output-fields=MESSAGE,_PID"]
    if log.get("cursor"):
        args.append("--after-cursor=" + log["cursor"])
    data = subprocess.check_output(args, timeout=20)
    for raw in data.splitlines():
        e = json.loads(raw)
        t = int(e["__REALTIME_TIMESTAMP"]) / 1e6
        if isinstance(e.get("MESSAGE"), str):
            observe(log, t, e.get("_PID"), e["MESSAGE"])
        log.update(cursor=e["__CURSOR"], last=t)
    if data:
        save_json(path, json.dumps(log))
    return log


def snapshot():
    history = journal()
    config = read(ROOT / "playlist-worker.json")
    channel = config["channel"]
    health = read(ROOT / "health.json")
    failed = set(health.get("failed", {}).values())
    titles = read(ROOT / "song-titles.json")
    fixes = read(ROOT / "resolutions.json")
    with closing(sqlite3.connect((JOBS / f"backlog-{channel}.sqlite3").resolve().as_uri()+"?mode=ro",
                                 uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = list(db.execute("""SELECT t.*,r.retry FROM tracks t JOIN requests r ON t.request=r.id
                               ORDER BY t.id DESC"""))
        meter = Meter(db, config.get("daily_units", 8500))
        remaining = meter.remaining()
        pause = db.execute("SELECT value FROM settings WHERE key='channel_pause'").fetchone()
        collecting = db.execute("SELECT count(*) FROM requests WHERE phase='collect'").fetchone()[0]
    songs = {}
    live = subprocess.check_output(["systemctl", "--user", "show", "ktv-worker.service",
                                    "-p", "MainPID", "--value"], text=True).strip()
    for row in rows:
        v = row["video"]
        if not re.fullmatch(ID, v):
            continue
        if v in songs:
            if row["result"] == "failed":
                songs[v]["past"].append(row["reason"])
            continue
        runs = history.get("runs", {}).get(v, [])
        run = runs[-1] if runs else {}
        receipt = read(JOBS / v / f"upload-{channel}.json")
        status = {"completed":"Completed", "failed":"Failed", "too_long":"Rejected"}.get(row["result"], "Queued")
        if not row["result"]:
            if receipt.get("url"):
                status = "YouTube"
            elif live != "0" and history.get("current") == [live, v]:
                status = "Processing"
            elif run.get("outcome") == "Deferred":
                status = "Deferred"
        songs[v] = dict(id=v, title=receipt.get("title") or run.get("title") or titles.get(v) or v,
                        status=status, retry=bool(row["retry"]), reason=row["reason"], past=[],
                        url=row["url"] or receipt.get("url"), flagged=bool(row["flagged"]),
                        runs=runs, fix=fixes.get(v), listed=v in failed, attempt=row["id"])
    for v in failed - songs.keys():
        if re.fullmatch(ID, v):
            songs[v] = dict(id=v, title=titles.get(v, v), status="Failed", listed=True,
                            runs=[], past=[], reason="Playlist entry only")
    return dict(at=time.time(), health=health.get("checked_at", 0), alerts=list(health.get("active", {})),
                free=health.get("free_gib"), songs=list(songs.values()), collecting=collecting,
                upload_limit=DAILY_UPLOAD_LIMIT, channel_pause=int(pause[0]) if pause else 0,
                uploads=recent_uploads(channel), units=remaining, limit=meter.limit, failed=len(failed),
                week=read(ROOT / "week.json"), debugger=read(ROOT / "debug-status.json"), revision=subprocess.check_output(
                    ["git", "rev-parse", "--short", "HEAD"], text=True).strip())


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in ("localhost:8765", "127.0.0.1:8765"):
            return self.send_error(403)
        if self.path not in ("/", "/status.json"):
            return self.send_error(404)
        data = Path("dashboard.html" if self.path == "/" else "work/dashboard.json").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ("text/html" if self.path == "/" else "application/json")+"; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    import threading
    import traceback
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        try:
            save_json(ROOT / "dashboard.json", json.dumps(snapshot(), ensure_ascii=False))
        except Exception:
            traceback.print_exc()
        time.sleep(15)
