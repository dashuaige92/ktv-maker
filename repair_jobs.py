"""Collect bounded production evidence and schedule exactly one retry per observed failure."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from contextlib import closing
from filelock import FileLock
import backlog
from upload import save_json

JOBS = Path("work/playlist-jobs")


def eligible(db, video):
    row = db.execute("SELECT id,result,reason FROM tracks WHERE video=? ORDER BY id DESC LIMIT 1",
                     (video,)).fetchone()
    return row if row and row["result"] == "failed" else None


def enqueue(db, expected):
    queued = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        for video, track in expected.items():
            row = eligible(db, video)
            if not row or row["id"] != track:
                continue
            key = f"repair:{track}"
            backlog.submit(db, key, "", "operator", video, retry=True)
            request = db.execute("SELECT * FROM requests WHERE comment=? AND source=?", (key, video)).fetchone()
            db.execute("INSERT INTO tracks(request,video) VALUES(?,?)", (request["id"], video))
            db.execute("UPDATE requests SET phase='ready' WHERE id=?", (request["id"],))
            queued.append(video)
    return queued


def inspect(db, video):
    row = eligible(db, video)
    if not row:
        return None
    job = JOBS / video
    detail = dict(row)
    detail["files"] = sorted(p.name for p in job.glob("*") if p.is_file())[:50]
    from lookup import get_json, youtube_music_credits, lyric_candidates
    try:
        info = get_json("https://www.youtube.com/oembed", url="https://youtu.be/" + video, format="json")
        detail.update(title=info["title"][:150], channel=info["author_name"][:100],
                      localized=youtube_music_credits(video))
        source = job / "ocr-source.mp4"
        if source.is_file():
            duration = float(subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(source)], timeout=10))
            detail["duration"] = duration
            candidates = lyric_candidates(detail["title"], None)
            detail["title_matches"] = [
                {"artist": str(c.get("artistName"))[:100], "duration": c.get("duration"),
                 "timed": bool(c.get("syncedLyrics"))}
                for c in candidates if abs((c.get("duration") or 0) - duration) <= 2][:5]
    except Exception as exc:
        detail["lookup_error"] = type(exc).__name__
    return detail


def record_resolution(sha, queued):
    if not queued:
        return
    changes = subprocess.check_output(["git", "show", "--format=", "--name-only", sha], text=True)
    names = [n for n in changes.splitlines() if re.fullmatch(r"[a-z_]+\.py", n)]
    diff = subprocess.check_output(["git", "show", "--format=", "--unified=0", sha, "--", "tests"],
                                   text=True, errors="replace")
    tests = re.findall(r"^\+ +def test_([a-z0-9_]+)\(", diff, re.M)
    message = f"{sha[:7]} - Updated {', '.join(names)} and requeued after deployment."
    if tests:
        message += " Regression checks included " + ", ".join(t.replace("_", " ") for t in tests[:4]) + "."
    path = Path("work/resolutions.json")
    history = json.loads(path.read_text()) if path.exists() else {}
    history.update(dict.fromkeys(queued, message))
    save_json(path, json.dumps(history))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sha")
    parser.add_argument("tracks", nargs="+")
    args = parser.parse_args()
    config = json.loads(Path("work/playlist-worker.json").read_text(encoding="utf-8-sig"))
    items = dict(item.split("=", 1) for item in args.tracks)
    if not all(re.fullmatch("[a-zA-Z0-9_-]{11}", v) for v in items):
        parser.error("Invalid source")
    with closing(backlog.open_db(JOBS, config["channel"])) as db:
        if args.sha == "inspect":
            print(json.dumps({v: d for v in items if (d := inspect(db, v))}))
            return
        with FileLock("work/release.lock", timeout=5), FileLock(str(JOBS / "playlist-worker.lock"), timeout=15):
            if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != args.sha:
                raise RuntimeError("Deployment changed")
            subprocess.run(["git", "diff", "--quiet", "HEAD"], check=True)
            subprocess.run(["systemctl", "--user", "is-active", "--quiet", "ktv-worker.timer"], check=True)
            queued = enqueue(db, {v: int(i) for v, i in items.items()})
            record_resolution(args.sha, queued)
            print(json.dumps(queued))


if __name__ == "__main__":
    main()
