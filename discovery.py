"""Ranked discovery snapshots and Oracle background admission."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata

from filelock import FileLock
from lookup import youtube_id
import housekeeping

ROOT = Path("work")
TARGET = dict(anime_new=225, anime_classic=270, pop_new=150, pop_classic=75,
              anime_deep=270, franchise=270, vtuber=150, vocaloid=90)
LIMIT = 3000
VIDEO = re.compile(r"[a-zA-Z0-9_-]{11}")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def open_catalogue(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS recordings(
            video TEXT PRIMARY KEY, artist TEXT, title TEXT, category TEXT,
            score INTEGER, identity TEXT UNIQUE);
        CREATE INDEX IF NOT EXISTS ranked ON recordings(category, score DESC, video);
        CREATE TABLE IF NOT EXISTS history(video TEXT PRIMARY KEY);
        CREATE VIEW IF NOT EXISTS eligible AS SELECT * FROM recordings r
            WHERE NOT EXISTS (SELECT 1 FROM history h WHERE h.video=r.video);
    """)
    return db


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def candidate(row):
    if not isinstance(row, dict) or set(row) != {"artist","title","category","score","url"}:
        raise ValueError("Unexpected candidate fields")
    for key in ("artist", "title", "url", "category"):
        if not isinstance(row[key], str) or not 1 <= len(row[key].strip()) <= 180:
            raise ValueError("Invalid " + key)
    if row["category"] not in TARGET or type(row["score"]) is not int or not 0 <= row["score"] <= 100:
        raise ValueError("Invalid category or score")
    video = youtube_id(row["url"])
    return dict(row, artist=row["artist"].strip(), title=row["title"].strip(),
                url="https://www.youtube.com/watch?v=" + video)


def insert_candidate(db, raw):
    r = candidate(raw)
    key = json.dumps([normalize(r["artist"]), normalize(r["title"])])
    db.execute("""INSERT INTO recordings VALUES(?,?,?,?,?,?)
        ON CONFLICT(video) DO UPDATE SET score=excluded.score, category=excluded.category
        WHERE recordings.identity=excluded.identity
        ON CONFLICT(identity) DO NOTHING""",
        (youtube_id(r["url"]), r["artist"], r["title"], r["category"], r["score"], key))


def ingest(db, rows):
    if not isinstance(rows, list):
        raise ValueError("Expected JSON array")
    with db:
        for raw in rows:
            insert_candidate(db, raw)


def context(db, query=None):
    counts = dict(db.execute("SELECT category,count(*) FROM eligible GROUP BY category"))
    info = {"target": TARGET, "eligible": counts,
            "needed": {k:max(0,v-counts.get(k,0)) for k,v in TARGET.items()}}
    if query:
        info["matches"] = []
        rows = db.execute("""SELECT video,artist,title,category,score,
            EXISTS(SELECT 1 FROM history h WHERE h.video=r.video) AS excluded
            FROM recordings r WHERE video=? OR instr(identity,?)>0
            ORDER BY score DESC,video LIMIT 11""", (query, json.dumps(normalize(query))[1:-1]))
        for row in rows:
            if len(info["matches"]) == 10 or len(encode(info))+len(encode(dict(row)))+60 > LIMIT:
                info["truncated"] = True
                break
            info["matches"].append(dict(row))
        if VIDEO.fullmatch(query):
            info["in_history"] = bool(db.execute("SELECT 1 FROM history WHERE video=?", (query,)).fetchone())
    return encode(info)


def brief(db, queries):
    """One bounded input per curator invocation, independent of library size."""
    if len(queries) > 2:
        raise ValueError("At most two targeted lookups per brief")
    report = json.loads(context(db))
    report["lookups"] = []
    for query in queries:
        result = json.loads(context(db, query))
        report["lookups"].append({k: result[k] for k in ("matches", "in_history", "truncated")
                                  if k in result})
    return encode(report)


def snapshot(db):
    ranked = []
    for category, target in TARGET.items():
        rows = db.execute("""SELECT artist,title,category,score,video FROM eligible
            WHERE category=? ORDER BY score DESC,video LIMIT ?""", (category,target))
        for i, row in enumerate(rows):
            item = dict(row)
            item["url"] = "https://www.youtube.com/watch?v=" + item.pop("video")
            ranked.append(((i+0.5)/target, item))
    ranked.sort(key=lambda pair: pair[0])
    return dict(version=1, revision=time.time_ns(), songs=[r for _,r in ranked])


def known(root):
    channel = json.loads((root/"playlist-worker.json").read_text(encoding="utf-8-sig"))["channel"]
    jobs = root/"playlist-jobs"
    file = jobs/f"backlog-{channel}.sqlite3"
    with closing(sqlite3.connect(file.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        ids = {v for v, in db.execute("SELECT DISTINCT video FROM tracks") if v and VIDEO.fullmatch(v)}
    ids.update(p.parent.name for p in jobs.glob(f"*/upload-{channel}.json")
               if VIDEO.fullmatch(p.parent.name))
    return ids


def receive(root, data):
    if (not isinstance(data, dict) or data.get("version") != 1
            or type(data.get("revision")) is not int or not 0 < data["revision"] < 2**63):
        raise ValueError("Invalid snapshot")
    songs = data.get("songs")
    if not isinstance(songs,list) or len(songs)>sum(TARGET.values()):
        raise ValueError("Invalid song list")
    checked = [candidate(row) for row in songs]
    counts = Counter(row["category"] for row in checked)
    if (songs != checked or len({r["url"] for r in checked}) != len(songs)
            or any(counts[k]>TARGET[k] for k in counts)):
        raise ValueError("Invalid preview entries")
    path = root/"discovery-preview.json"
    with FileLock(str(path)+".lock"):
        payload = encode(dict(version=1,revision=data["revision"],songs=checked))
        if path.exists():
            old = path.read_bytes()
            if old == payload:
                return
            if json.loads(old)["revision"] >= data["revision"]:
                raise ValueError("Stale snapshot")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(payload)
        tmp.replace(path)


def admit(root, db, channel, plan, *, parallel=False):
    """Worker lock held. Serialize the final idle check with intake."""
    import backlog
    if not plan.get("prepare", plan["background"]) or not (root/"automatic.enabled").is_file():
        return False
    try:
        data = json.loads((root/"discovery-preview.json").read_bytes())
        if data["version"] != 1 or not isinstance(data["songs"], list):
            return False
        videos = [youtube_id(candidate(row)["url"]) for row in data["songs"]]
    except (OSError, ValueError, TypeError, KeyError):
        return False
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        # Keep priority for collection and manual work without a future wait.
        if db.execute("""SELECT 1 FROM requests r WHERE r.author!='system:auto'
                       AND (r.phase='collect' OR (r.phase='ready' AND EXISTS (
                           SELECT 1 FROM tracks t
                           LEFT JOIN settings w ON w.key='wait:'||t.video
                           WHERE t.request=r.id AND t.result IS NULL
                             AND (w.value IS NULL OR CAST(w.value AS INTEGER)<=?)
                       ))) LIMIT 1""", (now,)).fetchone():
            return False
        if not housekeeping.buffer_open(root) or backlog.next_track(
                db, now, preparing=parallel or not plan["background"], parallel=parallel):
            return False
        seen = {row[0] for row in db.execute("SELECT DISTINCT video FROM tracks")}
        for video in videos:
            receipt = root/"playlist-jobs"/video/f"upload-{channel}.json"
            if not VIDEO.fullmatch(video) or video in seen or receipt.exists():
                continue
            backlog.submit(db, "auto:"+video, "", "system:auto", video)
            request = db.execute("SELECT * FROM requests WHERE comment=?", ("auto:"+video,)).fetchone()
            db.execute("INSERT INTO tracks(request,video) VALUES(?,?)", (request["id"], video))
            db.execute("UPDATE requests SET phase='ready' WHERE id=?", (request["id"],))
            return True
    return False


def preview(root, excluded):
    path = root/"discovery-preview.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_bytes())
        songs = [r for r in data["songs"] if youtube_id(r["url"]) not in excluded]
        return dict(live=(root/'automatic.enabled').is_file(), at=data["revision"]//10**9, count=len(songs), upcoming=songs[:10],
                    counts=Counter(r["category"] for r in songs), target=TARGET)
    except (OSError, ValueError, TypeError, KeyError):
        return None


def sync(db, server, identity, hosts):
    if not re.fullmatch(r"[\w.]+@[\w.-]+", server):
        raise ValueError("Expected user@host")
    def remote(action, payload=b""):
        return subprocess.run(["ssh", "-oBatchMode=yes","-oStrictHostKeyChecking=yes",
            "-oIdentitiesOnly=yes", "-oUserKnownHostsFile="+str(hosts), "-i", str(identity),
            server, "cd ktv-maker && .venv/bin/python discovery.py "+action],
            input=payload, stdout=subprocess.PIPE, check=True, timeout=90).stdout
    ids = json.loads(remote("history"))
    if not isinstance(ids,list) or not all(VIDEO.fullmatch(v) for v in ids):
        raise ValueError("Invalid history")
    with db:
        db.executemany("INSERT OR IGNORE INTO history VALUES(?)", ((v,) for v in ids))
    remote("receive", encode(snapshot(db)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["brief","import","sync","history","receive"])
    parser.add_argument("values", nargs="*")
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--hosts", type=Path, default=Path.home()/".ssh/ktv-oracle.pending")
    args = parser.parse_args()
    if args.action == "history":
        if sys.stdout.isatty():
            parser.error("Machine transfer only. Use brief.")
        sys.stdout.buffer.write(encode(sorted(known(ROOT))))
        return
    if args.action == "receive":
        receive(ROOT,json.loads(sys.stdin.buffer.read(8_000_000)))
        return
    ROOT.mkdir(exist_ok=True)
    with closing(open_catalogue(ROOT/"discovery.sqlite3")) as db:
        if args.action == "brief":
            if len(args.values) > 2:
                parser.error("Use at most two lookups")
            sys.stdout.buffer.write(brief(db,args.values))
            return
        if len(args.values) != 1:
            parser.error("Expected one argument")
        if args.action == "import":
            ingest(db,json.loads(Path(args.values[0]).read_text(encoding="utf-8-sig")))
        if args.action == "sync":
            if not args.identity:
                parser.error("Provide --identity")
            sync(db,args.values[0],args.identity,args.hosts)
        sys.stdout.buffer.write(context(db))


if __name__ == "__main__":
    main()
