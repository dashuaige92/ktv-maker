"""Durable per-channel intake, scheduling, feedback and Data API accounting."""
from datetime import datetime
import sqlite3
import time
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
PROGRESS = 25


class BudgetReached(Exception):
    pass


def open_db(root, channel):
    db = sqlite3.connect(root / f"backlog-{channel}.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS quota (day TEXT PRIMARY KEY, used INTEGER);
        CREATE TABLE IF NOT EXISTS comment_threads (parent TEXT PRIMARY KEY, video TEXT);
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY, comment TEXT, parent TEXT, author TEXT, source TEXT,
            playlist INTEGER, phase TEXT DEFAULT 'collect', token TEXT DEFAULT '',
            turn INTEGER DEFAULT 0, retry INTEGER DEFAULT 0,
            UNIQUE(comment,source,playlist));
        CREATE TABLE IF NOT EXISTS tracks (
            id INTEGER PRIMARY KEY, request INTEGER, video TEXT, result TEXT, reason TEXT,
            url TEXT, flagged INTEGER DEFAULT 0, UNIQUE(request,video));
        CREATE TABLE IF NOT EXISTS track_times (
            track INTEGER PRIMARY KEY, queued INTEGER, finished INTEGER);
        CREATE TRIGGER IF NOT EXISTS record_queue AFTER INSERT ON tracks
        BEGIN
            INSERT OR REPLACE INTO track_times(track,queued) VALUES(NEW.id,strftime('%s','now'));
        END;
        CREATE TRIGGER IF NOT EXISTS record_result AFTER UPDATE OF result ON tracks
        WHEN OLD.result IS NOT NEW.result
        BEGIN
            INSERT INTO track_times(track,finished) VALUES(NEW.id,
                CASE WHEN NEW.result IS NOT NULL THEN strftime('%s','now') END)
            ON CONFLICT(track) DO UPDATE SET finished=excluded.finished;
        END;
        CREATE INDEX IF NOT EXISTS worklist ON tracks(result,request,id);
        CREATE TABLE IF NOT EXISTS replies (
            id INTEGER PRIMARY KEY, request INTEGER, kind TEXT, body TEXT,
            baseline TEXT, sent INTEGER DEFAULT 0, UNIQUE(request,kind));
        CREATE TABLE IF NOT EXISTS reply_edits (
            id INTEGER PRIMARY KEY, reply INTEGER NOT NULL, old_url TEXT, new_url TEXT,
            status TEXT DEFAULT 'pending', UNIQUE(reply,old_url));
        CREATE TABLE IF NOT EXISTS reported (track INTEGER PRIMARY KEY, request INTEGER);
        CREATE TABLE IF NOT EXISTS likes (comment TEXT PRIMARY KEY, sent INTEGER DEFAULT 0);
    """)
    return db


def get(db, key):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))


class Meter:
    def __init__(self, db, limit=8500):
        self.db = db
        self.limit = min(9500, int(limit))
        if self.limit <= 0:
            raise ValueError("daily_units must be positive")
        self.floor = 0

    def day(self):
        return datetime.now(PACIFIC).date().isoformat()

    def remaining(self):
        day = self.day()
        row = self.db.execute("SELECT used FROM quota WHERE day=?", (day,)).fetchone()
        return self.limit - (row[0] if row else 0)

    def breakdown(self):
        prefix = f"usage:{self.day()}:"
        groups = {key[len(prefix):]: int(value) for key, value in self.db.execute(
            "SELECT key,value FROM settings WHERE key LIKE ?", (prefix+"%",))}
        older = self.limit - self.remaining() - sum(groups.values())
        if older > 0:
            groups["Unclassified or reserved"] = older
        return groups

    def charge(self, units, source="Other"):
        # Commit BEFORE making a request. Failed requests and restarts still count.
        with self.db:
            day = self.day()
            self.db.execute("INSERT OR IGNORE INTO quota VALUES (?,0)", (day,))
            if not self.db.execute(
                    "UPDATE quota SET used=used+? WHERE day=? AND used+?<=?",
                    (units, day, units, self.limit - self.floor)).rowcount:
                raise BudgetReached("local YouTube quota budget reached")
            key = f"usage:{day}:{source}"
            put(self.db, key, str(int(get(self.db, key) or 0) + units))

    def exhausted(self):
        with self.db:
            put(self.db, "quota_stop", self.day())
            self.db.execute("INSERT OR REPLACE INTO quota VALUES (?,?)", (self.day(), self.limit))


def submit(db, comment, parent, author, source, playlist=False, retry=False):
    db.execute("""INSERT OR IGNORE INTO requests(comment,parent,author,source,playlist,retry)
                  VALUES(?,?,?,?,?,?)""", (comment, parent, author, source, playlist, retry))


def reply(db, request, kind, body):
    if request["parent"]:
        db.execute("INSERT OR IGNORE INTO replies(request,kind,body) VALUES(?,?,?)",
                   (request["id"], kind, body))


def replacement(db, video, old, new):
    """Record the confirmed replacement and durable, per-reply URL edits together."""
    if old == new:
        return
    with db:
        db.execute("""UPDATE tracks SET url=? WHERE video=? AND result='completed' AND url=?""",
                   (new, video, old))
        # Include queued edits so consecutive replacements can be replayed in order.
        db.execute("""INSERT OR IGNORE INTO reply_edits(reply,old_url,new_url)
                      SELECT r.id,?,? FROM replies r JOIN tracks t ON r.request=t.request
                      WHERE t.video=? AND t.result='completed' AND t.url=? AND
                       (instr(r.body,?)>0 OR EXISTS (SELECT 1 FROM reply_edits e
                        WHERE e.reply=r.id AND e.new_url=? AND e.status='pending'))""",
                   (old, new, video, new, old, old))


def page(db, request, videos, token="", error=None):
    key = request["id"]
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM requests WHERE id=? AND phase='collect'", (key,)).fetchone():
            return
        db.executemany("INSERT OR IGNORE INTO tracks(request,video) VALUES(?,?)",
                       ((key, video) for video in videos))
        if token:
            db.execute("UPDATE requests SET token=?,turn=? WHERE id=?", (token, time.time_ns(), key))
            return
        count = db.execute("SELECT count(*) FROM tracks WHERE request=?", (key,)).fetchone()[0]
        db.execute("UPDATE requests SET phase=?,token='',turn=0 WHERE id=?",
                   ("ready" if count and not error else "done", key))
        if error or not count:
            db.execute("DELETE FROM tracks WHERE request=?", (key,))
            reply(db, request, "invalid", error or "No accessible songs were found in that request.")
            return
        if request["parent"]:
            db.execute("INSERT OR IGNORE INTO likes(comment) VALUES(?)", (request["comment"],))
        if request["playlist"]:
            reply(db, request, "accepted",
                  f"Playlist {request['source']} accepted! {count} unique songs queued. "
                  f"I’ll post progress here every {PROGRESS} songs and when finished.")


BUFFER_SIZE = 4


def buffered(db):
    return db.execute("""SELECT count(DISTINCT t.video) FROM tracks t
        JOIN requests r ON r.id=t.request JOIN settings s ON s.key='prepared:'||t.video
        WHERE r.phase='ready' AND t.result IS NULL""").fetchone()[0]


def busy_tracks(db):
    return {r[0] for r in db.execute(
        "SELECT value FROM settings WHERE key IN ('processing_track','secondary_track','publisher_track')")}


def next_track(db, now, preparing=False, *, parallel=False):
    # Rank before excluding deferred tracks. GPU waits still occupy priority places.
    return db.execute("""
        WITH served AS (SELECT author,max(turn) AS last FROM requests
                        WHERE phase!='collect' GROUP BY author),
        pending AS (
            SELECT r.*,t.id AS track,t.video,served.last AS last_turn,
                   (r.author='system:auto' OR r.playlist OR EXISTS(SELECT 1 FROM requests p
                     WHERE p.comment=r.comment AND p.id!=r.id)) AS bundle
            FROM requests r JOIN served USING(author)
            JOIN tracks t ON t.request=r.id WHERE r.phase='ready' AND t.result IS NULL),
        ranked AS (
            SELECT *, (bundle OR row_number() OVER (
                PARTITION BY author,bundle ORDER BY id,track)>3) AS bulk FROM pending)
        SELECT ranked.* FROM ranked
        LEFT JOIN settings prepared ON prepared.key='prepared:'||ranked.video
        WHERE (NOT ? OR prepared.key IS NULL OR (NOT bulk AND NOT ?))
        AND (NOT ? OR NOT EXISTS (
            SELECT 1 FROM settings s JOIN tracks active ON active.id=CAST(s.value AS INTEGER)
            WHERE s.key IN ('processing_track','secondary_track','publisher_track')
              AND active.video=ranked.video))
        AND NOT EXISTS (SELECT 1 FROM settings s WHERE s.key='gpu:'||ranked.video)
        AND NOT EXISTS (SELECT 1 FROM settings s WHERE s.key='wait:'||ranked.video
                         AND CAST(s.value AS INTEGER)>?)
        ORDER BY bulk,(author='system:auto'),(bulk AND prepared.key IS NULL),
                 last_turn,turn,id,track LIMIT 1""", (preparing, parallel, parallel, now)).fetchone()


def claim(db, now, preparing=False, *, owner="processing_track", parallel=False, publishing=False):
    # Each owner holds a separate OS lock. Serialize selection with cancellation
    # and exclude duplicate requests for the same video across workers.
    with db:
        db.execute("BEGIN IMMEDIATE")
        item = next_track(db, now, preparing, parallel=parallel)
        if item and parallel and preparing and item["bulk"]:
            active = db.execute("""SELECT count(*) FROM settings s JOIN tracks t
                ON t.id=CAST(s.value AS INTEGER)
                WHERE s.key IN ('processing_track','secondary_track')
                AND NOT EXISTS (SELECT 1 FROM settings WHERE key='prepared:'||t.video)""").fetchone()[0]
            if buffered(db) + active >= BUFFER_SIZE:
                return None
        if item and publishing and not get(db, "prepared:" + item["video"]):
            return None
        if item:
            put(db, owner, str(item["track"]))
        return item


def cancel(db, request, track, protected):
    """Cancel pending members of one request, leaving other requests intact."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM requests WHERE id=? AND phase IN ('ready','collect')",
                         (request,)).fetchone()
        if not row or (track and row["phase"] == "collect"):
            return None
        busy = busy_tracks(db)
        candidates = db.execute("SELECT id,video FROM tracks WHERE request=? AND result IS NULL",
                                (request,)).fetchall()
        removed = [r["id"] for r in candidates if (not track or track == r["id"])
                   and str(r["id"]) not in busy and not protected(r["video"])]
        if not removed and row["phase"] != "collect":
            return None
        db.executemany("UPDATE tracks SET result='cancelled',reason='cancelled by operator' WHERE id=?",
                       [(i,) for i in removed])
        db.execute("""DELETE FROM settings WHERE key LIKE 'gpu:%' AND NOT EXISTS (
            SELECT 1 FROM tracks WHERE result IS NULL AND 'gpu:'||video=settings.key)""")
        if len(removed) == len(candidates) or row["phase"] == "collect":
            db.execute("UPDATE requests SET phase='cancelled',token='' WHERE id=?", (request,))
        return len(removed)


def finish(db, item, result, reason="", url="", flagged=False):
    with db:
        db.execute("DELETE FROM settings WHERE key=?", ("gpu:" + item["video"],))
        db.execute("DELETE FROM settings WHERE key=?", ("wait:" + item["video"],))
        db.execute("UPDATE requests SET turn=? WHERE id=?", (time.time_ns(), item["id"]))
        db.execute("UPDATE tracks SET result=?,reason=?,url=?,flagged=? WHERE id=?",
                   (result, reason, url, bool(flagged), item["track"]))
        key = item["id"]
        total, done = db.execute("SELECT count(*),count(result) FROM tracks WHERE request=?",
                                 (key,)).fetchone()
        if done == total:
            db.execute("UPDATE requests SET phase='done' WHERE id=?", (key,))
        if not item["playlist"]:
            message = (f"Your karaoke request is ready! {url}" if url else
                       f"We couldn't make karaoke for https://youtu.be/{item['video']} "
                       f"because {reason}. We'll look into it.")
            if url and reason:
                message += "\n" + reason
            reply(db, item, "result", message)
        elif done == total or done % PROGRESS == 0:
            # rowid order can differ from completion order when processing is delayed.
            rows = db.execute("""SELECT video,url,reason FROM tracks WHERE request=?
                               AND result IS NOT NULL AND id NOT IN
                               (SELECT track FROM reported WHERE request=?) ORDER BY id""",
                              (key, key)).fetchall()
            title = "finished" if done == total else "progress"
            details = [" ".join(filter(None, (r["url"], r["reason"]))) if r["url"]
                       else f"{r['video']}: {r['reason']}" for r in rows]
            if any(not r["url"] and r["reason"] != "cancelled by operator" for r in rows):
                details.append("We’ll look into the unsuccessful requests.")
            reply(db, item, str(done),
                  f"Playlist {item['source']} {title} ({done}/{total})\n" + "\n".join(details))
            db.execute("""INSERT OR IGNORE INTO reported SELECT id,request FROM tracks
                          WHERE request=? AND result IS NOT NULL""", (key,))


def retry_failed(db, video):
    with db:
        if db.execute("""SELECT 1 FROM tracks t JOIN requests r ON r.id=t.request
                       WHERE t.video=? AND t.result IS NULL AND r.phase='ready'""", (video,)).fetchone():
            return
        latest = db.execute("SELECT result FROM tracks WHERE video=? AND result IS NOT NULL ORDER BY id DESC LIMIT 1",
                            (video,)).fetchone()
        if latest and latest[0] == "completed":
            return
        key = f"retry:{video}:{time.time_ns()}"
        submit(db, key, "", "operator", video, retry=True)
        row = db.execute("SELECT * FROM requests WHERE comment=?", (key,)).fetchone()
        page(db, row, [video])
