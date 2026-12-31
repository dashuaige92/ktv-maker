"""Loopback operations dashboard. Only waiting queue items can be cancelled."""
import secrets
import threading
import json
import re
import sqlite3
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from contextlib import closing
from backlog import busy_tracks, Meter, cancel, get
from upload import UPLOADS, save_json
from scheduling import schedule
from discovery import preview

ROOT = Path("work")
TOKEN = secrets.token_urlsafe(32)
WAKE = threading.Event()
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


LYRIC_NOTES = {
    "timed-miss": "LRCLIB — no usable timed LRC matched the recording.",
    "no-timing": "LRCLIB — no synced lyrics among matching candidates.",
    "invalid-timing": "LRCLIB — candidate timestamps could not be parsed.",
    "unverified-timing": "LRCLIB — candidate timing could not be verified against the vocals.",
    "missing-UtaTen": "UtaTen — no usable lyric text found.",
    "missing-LRCLIB": "LRCLIB — no usable plain lyrics found.",
    "no-model": "Whisper — no local model available.",
    "no-subtitles": "YouTube — no Japanese VTT subtitle track available.",
    "rejected-subtitles": "Japanese subtitles — failed lyric verification.",
}


def observe(log, t, pid, msg, slot="current"):
    runs = log.setdefault("runs", {})
    started = re.fullmatch(f"({ID}): checking audio and lyrics", msg)
    uploading = re.fullmatch(f"KTV_PUBLISH ({ID})", msg)
    if uploading and runs.get(uploading[1]):
        log[slot] = [pid, uploading[1]]
        runs[uploading[1]][-1]["stages"].append(["Upload", t])
        return
    if started:
        video = started[1]
        log[slot] = [pid, video]
        runs.setdefault(video, []).append(dict(start=t, stages=[["Source & lyrics", t]]))
        return
    if slot not in log or log[slot][0] != pid:
        return
    video = log[slot][1]
    run = runs[video][-1]
    def note(text):
        notes = run.setdefault("diagnostics", [])
        if text and text not in notes:
            notes.append(text)

    if msg.startswith(f"KTV_LYRICS {video} "):
        note(LYRIC_NOTES.get(msg.split(" ", 2)[2]))
    elif msg.startswith(f"{video}: No usable timed LRC") and not run.get("diagnostics"):
        note(LYRIC_NOTES["timed-miss"])
    elif msg.startswith(f"{video}: transcript did not match enough"):
        for source in ("UtaTen", "LRCLIB", "provided"):
            if f"the {source} lyrics" in msg:
                note(f"Whisper — too little of the {source} text matched the vocals.")
    elif msg.startswith(f"{video}: No usable Whisper timing"):
        if not any("Whisper" in s for s in run.get("diagnostics", [])):
            note("Whisper — no usable timing obtained.")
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
        elif "No usable timing from timed LRC" in msg:
            if not any("subtitle" in s for s in run.get("diagnostics", [])):
                note("Japanese subtitles — no verified timing obtained.")
            notes = run.get("diagnostics", [])
            if any("text matched the vocals" in entry for entry in notes):
                run["detail"] = "Published lyrics did not match the vocals closely enough."
            elif all(LYRIC_NOTES[key] in notes for key in ("missing-UtaTen", "missing-LRCLIB")):
                run["detail"] = "No published lyrics or verified subtitles found."
            else:
                run["detail"] = "Lyrics — timing fallback exhausted."
        elif run["outcome"] == "Deferred":
            code = re.search(r"LALAL\.AI [\w/]+ returned HTTP (\d{3})", msg)
            if code:
                run["detail"] = f"Stem separation — LALAL.AI returned HTTP {code[1]}."
            elif "uploadLimitExceeded" in msg:
                run["detail"] = "Upload — YouTube channel upload limit reached."
            elif "quotaExceeded" in msg or "dailyLimitExceeded" in msg:
                run["detail"] = "YouTube API quota exhausted."
        log.pop(slot)


def journal():
    path = ROOT / "stage-history-v3.json"
    log = read(path)
    args = ["journalctl", "--user", "-u", "ktv-worker.service", "-u", "ktv-secondary.service",
            "-u", "ktv-publish.service", "-o", "json", "--no-pager",
            "--output-fields=MESSAGE,_PID,_SYSTEMD_USER_UNIT"]
    if log.get("cursor"):
        args.append("--after-cursor=" + log["cursor"])
    data = subprocess.check_output(args, timeout=20)
    for raw in data.splitlines():
        e = json.loads(raw)
        t = int(e["__REALTIME_TIMESTAMP"]) / 1e6
        if isinstance(e.get("MESSAGE"), str):
            slot = {"ktv-secondary.service": "secondary", "ktv-publish.service": "publisher"}.get(
                e.get("_SYSTEMD_USER_UNIT"), "current")
            observe(log, t, e.get("_PID"), e["MESSAGE"], slot)
        log.update(cursor=e["__CURSOR"], last=t)
    if not path.exists():
        # Replay retained journal events once, keeping runs older than journal retention.
        for video, old in read(ROOT / "stage-history-v2.json").get("runs", {}).items():
            runs = log.setdefault("runs", {}).setdefault(video, [])
            starts = {run["start"] for run in runs}
            runs.extend(run for run in old if run["start"] not in starts)
            runs.sort(key=lambda run: run["start"])
    if data or not path.exists():
        save_json(path, json.dumps(log))
    return log


def waiting(db, channel):
    busy = busy_tracks(db)
    groups = {}
    for row in db.execute("""SELECT r.id,r.source,r.playlist,r.phase,t.id AS track,t.video
        FROM requests r LEFT JOIN tracks t ON r.id=t.request AND t.result IS NULL
        WHERE r.phase IN ('collect','ready') ORDER BY r.id,t.id"""):
        group = groups.setdefault(row["id"], dict(id=row["id"], source=row["source"],
                    playlist=bool(row["playlist"]), importing=row["phase"]=="collect", items=[]))
        video = row["video"]
        if (video and re.fullmatch(ID,video) and str(row["track"]) not in busy and
                not (JOBS/video/f"upload-{channel}.json").exists()):
            group["items"].append([row["track"],video])
    return [g for g in groups.values() if g["items"] or g["importing"]]


WINDOWS_REPLY = "Windows debugger · historical reply only"


def conversation_data(key):
    if key == "windows-reply":
        archive = read(ROOT / "windows-reply.json")
        return dict(status=WINDOWS_REPLY, messages=[archive["reply"]]) if archive else {}
    match = re.fullmatch(r"(repair-[0-9a-f]{16}(?:-[0-9]+)?)/(conversation-[0-9]+\.json|proposal\.txt)", key)
    if not match:
        return {}
    path = ROOT / match[1] / match[2]
    if path.is_symlink() or path.parent.is_symlink():
        return {}
    if path.name == "proposal.txt":
        try:
            return dict(status="Historical reply only", messages=[path.read_text(encoding="utf-8")])
        except (OSError, UnicodeError):
            return {}
    return read(path)


def conversation_index(folder):
    calls = []
    for path in sorted(folder.glob("conversation-*.json")):
        key = folder.name + "/" + path.name
        entry = conversation_data(key)
        if entry:
            calls.append(dict(key=key, at=entry.get("started_at") or path.stat().st_mtime,
                              status=entry["status"] if "started_at" in entry else "Partial historical log"))
    proposal = folder / "proposal.txt"
    if not calls and proposal.is_file() and proposal.stat().st_size:
        calls.append(dict(key=folder.name + "/proposal.txt", at=proposal.stat().st_mtime,
                          status="Historical reply only"))
    return calls


def repair_history():
    """Read existing repair receipts without publishing raw evidence or model output."""
    history = {}
    archive = read(ROOT / "windows-reply.json")
    if archive:
        call = dict(key="windows-reply", at=archive["at"], status=WINDOWS_REPLY)
        repair = dict(conversations=[call], round=1, prepared_at=archive["at"],
                      verified_at=archive["verified"], commit=archive["commit"],
                      outcome="Windows debugger · release verified")
        for video, attempt in archive["attempts"].items():
            history[(video, attempt)] = [repair]
    rounds = read(ROOT / "cloud-state.json").get("rounds", {})
    for folder in ROOT.glob("repair-*"):
        batch = re.fullmatch(r"repair-([0-9a-f]{16})(?:-(\d+))?", folder.name)
        if not batch:
            continue
        plan = folder / "plan.json"
        evidence = read(plan).get("evidence", {})
        if not evidence:
            continue
        verified = folder / "verified.json"
        release = re.match(r"Verified Oracle release ([0-9a-f]{40})\.", str(read(verified)))
        number = int(batch[2] or 0)
        state = rounds.get(batch[1], {})
        try:
            prepared = plan.stat().st_mtime
            deployed = verified.stat().st_mtime if release else None
        except OSError:
            continue
        outcome = ("Proposal saved · no verified release recorded" if (folder / "proposal.txt").exists()
                   else "Prepared only · no proposal recorded")
        if release:
            outcome = "Release verified"
        elif state.get("number") == number + 1:
            outcome = state.get("outcome", outcome)
        repair = dict(conversations=conversation_index(folder), round=number + 1, prepared_at=prepared, verified_at=deployed,
                      commit=release[1] if release else None, outcome=outcome)
        for video, item in evidence.items():
            if type(item.get("id")) is int:
                history.setdefault((video, item["id"]), []).append(repair)
    for repairs in history.values():
        repairs.sort(key=lambda repair: repair["prepared_at"])
    return history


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
        rows = list(db.execute("""SELECT t.*, r.author, r.retry, r.parent, r.comment, (
                                   SELECT parent.id FROM tracks parent
                                   WHERE parent.id=CAST(substr(r.comment, 8) AS INTEGER)
                                     AND r.comment='repair:' || parent.id AND parent.video=t.video
                               ) AS repair_parent
                               FROM tracks t JOIN requests r ON t.request=r.id
                               WHERE t.result IS NOT 'cancelled' ORDER BY t.id DESC"""))
        pending = waiting(db, channel)
        busy = busy_tracks(db)
        meter = Meter(db, config.get("daily_units", 8500))
        remaining = meter.remaining()
        usage = meter.breakdown()
        plan = schedule(db, meter, config)
        gpu = {key[4:] for key, in db.execute("SELECT key FROM settings WHERE key LIKE 'gpu:%'")}
        prepared = {key[9:] for key, in db.execute(
            "SELECT key FROM settings WHERE key LIKE 'prepared:%' AND value != ''")}
        waits = {key[5:]: int(value) for key, value in db.execute(
            "SELECT key,value FROM settings WHERE key LIKE 'wait:%'")}
        collecting = db.execute("SELECT count(*) FROM requests WHERE phase='collect'").fetchone()[0]
        hosts = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='comment_threads'").fetchone():
            hosts = dict(db.execute("SELECT parent,video FROM comment_threads"))
        times = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='track_times'").fetchone():
            times = {t["track"]: t for t in db.execute("SELECT * FROM track_times")}
    uploaded = {}
    for path in UPLOADS.glob(f"{channel}-*.json"):
        state = read(path)
        if state.get("video_id") and state.get("uploaded_at"):
            uploaded[state["video_id"]] = state["uploaded_at"]
    # Retries belong to the original source. Surface any viewer interest first.
    origins = {}
    for row in rows:
        if row["author"] == "system:auto":
            origins.setdefault(row["video"], "auto")
        elif row["parent"]:
            origins[row["video"]] = "viewer"
    songs = {}
    comments = {}
    repairs = repair_history()
    retries = {row["repair_parent"]: row["id"] for row in rows if row["repair_parent"]}
    live = subprocess.check_output(["systemctl", "--user", "show", "ktv-worker.service",
                                    "ktv-secondary.service", "ktv-publish.service",
                                    "-p", "MainPID", "--value"], text=True).split()
    running = {entry[1] for key in ("current", "secondary", "publisher")
               if (entry := history.get(key)) and entry[0] in live and entry[0] != "0"}
    now = time.time()
    for row in rows:
        v = row["video"]
        if not re.fullmatch(ID, v):
            continue
        links = comments.setdefault(v, [])
        host = hosts.get(row["parent"])
        if host and re.fullmatch(ID, host) and re.fullmatch(r"[A-Za-z0-9_.-]+", row["comment"] or ""):
            url = f"https://www.youtube.com/watch?v={host}&lc={row['comment']}"
            if url not in links:
                links.append(url)
        stamp = times.get(row["id"], {})
        runs = history.get("runs", {}).get(v, [])
        failure = dict(attempt=row["id"], reason=row["reason"], failed_at=stamp["finished"] if stamp else None,
                       retry_attempt=retries.get(row["id"]), repairs=repairs.get((v, row["id"]), []))
        if row["result"] == "failed" and failure["failed_at"]:
            match = next((r for r in reversed(runs) if r.get("outcome") == "Failed"
                          and int(r["end"]) in (failure["failed_at"], failure["failed_at"] + 1)
                          and r["start"] >= (stamp["queued"] or 0)), None)
            if match:
                failure["reason"] = match.get("detail") or f'{match["stages"][-1][0]} — {row["reason"]}'
                failure["diagnostics"] = match.get("diagnostics", [])
        if v in songs:
            if row["result"] == "failed":
                songs[v]["past"].append(row["reason"])
                songs[v]["failures"].append(failure)
            continue
        run = runs[-1] if runs else {}
        receipt = read(JOBS / v / f"upload-{channel}.json")
        status = {"completed":"Completed", "failed":"Failed", "too_long":"Rejected"}.get(row["result"], "Queued")
        if not row["result"]:
            if receipt.get("url"):
                status = "YouTube"
            elif (v not in gpu and str(row["id"]) in busy and v in running):
                status = "Processing"
            elif v not in gpu and waits.get(v, 0) > now:
                status = "Deferred"
        url = receipt.get("url") or row["url"]
        queued = stamp["queued"] if stamp else None
        finished = stamp["finished"] if stamp else None
        started = run.get("start")
        if queued and started and started < queued:
            started = None
        if not finished and not queued and row["result"]:
            finished = run.get("end")
        upload_time = uploaded.get((url or "").split("=")[-1]) if status == "Completed" else None
        songs[v] = dict(queued_at=queued, started_at=started, finished_at=finished, uploaded_at=upload_time,
                        id=v, title=receipt.get("title") or run.get("title") or titles.get(v) or v,
                        origin=origins.get(v), status=status, retry=bool(row["retry"]), automatic_retry=bool(row["repair_parent"]),
                        reason=row["reason"], past=[], failures=[failure] if row["result"] == "failed" else [],
                        comments=links, gpu_pending=v in gpu and status == "Queued",
                        upload_ready=status == "Queued" and v not in gpu and v in prepared,
                        retry_at=waits.get(v) if status in ("Deferred", "YouTube") else None,
                        url=url, flagged=bool(row["flagged"]),
                        runs=runs, fix=fixes.get(v), listed=v in failed, attempt=row["id"])
    for v in failed - songs.keys():
        if re.fullmatch(ID, v):
            songs[v] = dict(id=v, title=titles.get(v, v), status="Failed", listed=True,
                            runs=[], past=[], reason="Playlist entry only")
    return dict(at=now, pending=pending, health=health.get("checked_at", 0), alerts=list(health.get("active", {})),
                discovery=preview(ROOT, set(songs)),
                free=health.get("free_gib"), songs=list(songs.values()), collecting=collecting,
                upload_limit=plan["capacity"], channel_pause=plan["pause"], schedule=plan,
                uploads=plan["uploads"], units=remaining, limit=meter.limit, usage=usage, failed=len(failed),
                week=read(ROOT / "week.json"), debugger=read(ROOT / "debug-status.json"), revision=subprocess.check_output(
                    ["git", "rev-parse", "--short", "HEAD"], text=True).strip())


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        host = self.headers.get("Host")
        if (self.path != "/cancel" or host not in ("localhost:8765","127.0.0.1:8765")
                or self.headers.get("Origin") != "http://" + host
                or self.headers.get("X-KTV-Token") != TOKEN
                or self.headers.get("Content-Type") != "application/json"):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 256:
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            request, track = body["request"], body["track"]
            if not (type(request) is int and type(track) is int and
                    0 < request < 2**63 and 0 <= track < 2**63):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        channel = read(ROOT/"playlist-worker.json")["channel"]
        path = JOBS/f"backlog-{channel}.sqlite3"
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True)) as db:
            db.row_factory = sqlite3.Row
            count = cancel(db, request, track, lambda v: not re.fullmatch(ID,v) or
                           (JOBS/v/f"upload-{channel}.json").exists())
        if count is None:
            return self.send_error(409)
        WAKE.set()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(cancelled=count)).encode())

    def do_GET(self):
        if self.headers.get("Host") not in ("localhost:8765", "127.0.0.1:8765"):
            return self.send_error(403)
        if self.path.startswith("/conversation/"):
            if self.headers.get("X-KTV-Token") != TOKEN:
                return self.send_error(403)
            entry = conversation_data(self.path.removeprefix("/conversation/"))
            if not entry:
                return self.send_error(404)
            data = json.dumps(entry).encode()
        elif self.path in ("/", "/status.json"):
            data = Path("dashboard.html" if self.path == "/" else "work/dashboard.json").read_bytes()
        else:
            return self.send_error(404)
        self.send_response(200)
        if self.path == "/status.json":
            self.send_header("X-KTV-Token", TOKEN)
        self.send_header("Content-Type", ("text/html" if self.path == "/" else "application/json")+"; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    import traceback
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        try:
            save_json(ROOT / "dashboard.json", json.dumps(snapshot(), ensure_ascii=False))
        except Exception:
            traceback.print_exc()
        WAKE.wait(15)
        WAKE.clear()
