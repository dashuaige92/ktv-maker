"""Ingest comments and run a bounded turn of the internal backlog."""

import argparse
from collections import defaultdict
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from itertools import chain
import json
import logging
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from filelock import FileLock
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from requests import RequestException

import backlog as b
import scheduling
import os
import split
import batch
import housekeeping
from lookup import youtube_id
from upload import (DEFAULT_VISIBILITY, MANAGE_SCOPE, TOKEN_FILE,
                    api_diagnostic, owned_video, save_json,
                    verify_channel)


API = "https://www.googleapis.com/youtube/v3/"
TRACK_ERRORS = (OSError, ValueError, KeyError, RequestException)
LOG = logging.getLogger(__name__)
COMMENT_LINK = re.compile(
    r"(?<![\w./:@-])(?:https?://)?(?:(?:www\.|music\.|m\.)?youtube\.com|youtu\.be)/[^\s<>\x22]+",
    re.I,
)


class YouTubeError(ValueError):
    def __init__(self, method, resource, response):
        super().__init__(f"{method} {resource}: {api_diagnostic(response)}")
        self.status = response.status_code
        try:
            self.reasons = {entry.get("reason") for entry in response.json()["error"]["errors"]}
        except (KeyError, TypeError, ValueError):
            self.reasons = set()

    @property
    def comment_unavailable(self):
        return self.status == 404 or bool(self.reasons & {
            "commentNotFound", "parentCommentNotFound", "commentsDisabled", "operationNotSupported",
        })


def api(session, method, resource, expected=200, **kwargs):
    response = session.request(method, API + resource, timeout=30, allow_redirects=False, **kwargs)
    if response.status_code != expected:
        raise YouTubeError(method, resource, response)
    return response.json() if expected != 204 else None


def verify_playlists(session, channel, playlists):
    result = api(session, "GET", "playlists", params={"part": "snippet", "id": ",".join(playlists)})
    owners = {item["id"]: item["snippet"]["channelId"] for item in result["items"]}
    if any(owners.get(playlist) != channel for playlist in playlists):
        raise ValueError("Each playlist must be accessible and owned by the configured channel")


def playlist_entries(session, playlist_id):
    entries = defaultdict(list)
    params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
    while True:
        page = api(session, "GET", "playlistItems", params=params)
        for item in page["items"]:
            video = item["contentDetails"].get("videoId", "")
            if batch.VIDEO_ID.fullmatch(video):
                entries[video].append(item["id"])
        if not page.get("nextPageToken"):
            return entries
        params["pageToken"] = page["nextPageToken"]


def add_entry(session, video, destination_id, destination_entries):
    if video not in destination_entries:
        inserted = api(session, "POST", "playlistItems", params={"part": "snippet"}, json={
            "snippet": {"playlistId": destination_id,
                        "resourceId": {"kind": "youtube#video", "videoId": video}},
        })
        destination_entries.setdefault(video, []).append(inserted["id"])


def request_links(text):
    for match in COMMENT_LINK.finditer(text):
        link = match[0].rstrip(".,;:!?)]}’”'")
        link = "https://" + re.sub(r"^https?://", "", link, flags=re.I)
        parts = urlsplit(link)
        host = parts.hostname
        path = parts.path.strip("/").split("/")
        if host != "youtu.be" and path == ["playlist"]:
            pid = parse_qs(parts.query).get("list", [""])[0]
            if re.fullmatch(r"[A-Za-z0-9_-]{2,128}", pid) and not pid.startswith(("RD", "UL")):
                yield pid, True
            continue
        if host != "youtu.be" and len(path) == 2 and path[0] in {"shorts", "live"}:
            link = f"https://www.youtube.com/watch?v={path[1]}"
        elif host == "m.youtube.com":
            link = link.replace(parts.netloc, "www.youtube.com", 1)
        try:
            yield youtube_id(link), False
        except ValueError:
            continue


def comment_video_ids(text):
    for video, playlist in request_links(text):
        if not playlist:
            yield video


def comment_pages(session, resource, params):
    params = dict(params, maxResults=100, textFormat="plainText")
    while True:
        page = api(session, "GET", resource, params=params)
        yield from page["items"]
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def scan(session, channel, db):
    until = datetime.now(timezone.utc).replace(microsecond=0)
    cursor = b.get(db, "before")
    first_scan = not cursor
    if not cursor:
        checkpoint = batch.JOBS / f"comment-scan-{channel}.json"
        old = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.is_file() else {}
        if old.get("feedback") or old.get("imported"):
            raise ValueError("Legacy comment feedback still pending. Reconcile before migration.")
        cursor = old.get("before", (until - timedelta(minutes=5)).isoformat())
        with db:
            b.put(db, "before", cursor)
    since = datetime.fromisoformat(cursor)
    if not first_scan:
        since = max(since - timedelta(minutes=2), datetime.fromisoformat(b.get(db, "cutover") or cursor))
    else:
        with db:
            b.put(db, "cutover", cursor)
    # Recover host videos for older requests during normal pagination.
    missing = {row[0] for row in db.execute("""
        SELECT parent FROM requests WHERE parent != ''
        EXCEPT SELECT parent FROM comment_threads""")}
    added = 0
    for thread in comment_pages(session, "commentThreads", {
            "part": "snippet,replies", "allThreadsRelatedToChannelId": channel, "order": "time"}):
        snippet = thread["snippet"]
        if not snippet.get("videoId"):
            continue
        top = snippet["topLevelComment"]
        if top["id"] in missing:
            with db:
                db.execute("INSERT OR IGNORE INTO comment_threads VALUES (?,?)",
                           (top["id"], snippet["videoId"]))
        replies = thread.get("replies", {}).get("comments", [])
        if snippet["totalReplyCount"] > len(replies):
            replies = comment_pages(session, "comments", {"part": "snippet", "parentId": top["id"]})
        for comment in chain((top,), replies):
            detail = comment["snippet"]
            author = (detail.get("authorChannelId") or {}).get("value")
            if author == channel:
                continue
            published = datetime.fromisoformat(detail["publishedAt"].replace("Z", "+00:00"))
            if since <= published < until:
                with db:
                    start = db.total_changes
                    for source, playlist in request_links(detail.get("textOriginal") or detail["textDisplay"]):
                        b.submit(db, comment["id"], top["id"], author or comment["id"], source, playlist)
                    if db.total_changes > start:
                        added += db.total_changes - start
                        db.execute("INSERT OR IGNORE INTO comment_threads VALUES (?,?)",
                                   (top["id"], snippet["videoId"]))
    with db:
        b.put(db, "before", until.isoformat())
    LOG.info("Comment scan added %d request(s)", added)


def expand(session, db, config):
    # Limit intake work per poll, not the number of songs in a playlist.
    rows = db.execute("""SELECT * FROM requests WHERE phase='collect' AND playlist=0
                         ORDER BY id LIMIT 50""").fetchall()
    if rows:
        result = api(session, "GET", "videos", params={
            "part": "status", "id": ",".join(dict.fromkeys(r["source"] for r in rows))})
        available = {item["id"] for item in result["items"] if item["status"]["privacyStatus"] != "private"}
        for row in rows:
            b.page(db, row, [row["source"]] if row["source"] in available else [])
    for _ in range(10):
        row = db.execute("""SELECT * FROM requests WHERE phase='collect' AND playlist=1
                            ORDER BY turn,id LIMIT 1""").fetchone()
        if not row:
            break
        pid = row["source"]
        if pid in {config.get(k) for k in ("requests", "queue", "completed", "flagged", "failed")}:
            b.page(db, row, [], error="Please submit a music playlist rather than a service playlist.")
            continue
        params = {"part": "contentDetails,status", "playlistId": pid, "maxResults": 50}
        if row["token"]:
            params["pageToken"] = row["token"]
        try:
            if not row["token"]:
                sources = api(session, "GET", "playlists", params={"part": "status", "id": pid})
                if not sources["items"] or sources["items"][0]["status"]["privacyStatus"] == "private":
                    b.page(db, row, [], error=f"Couldn't read playlist {pid}. Please share a public or unlisted playlist.")
                    continue
            data = api(session, "GET", "playlistItems", params=params)
        except YouTubeError as error:
            if "invalidPageToken" in error.reasons and row["token"]:
                with db:
                    db.execute("DELETE FROM tracks WHERE request=?", (row["id"],))
                    db.execute("UPDATE requests SET token='', turn=? WHERE id=?", (time.time_ns(), row["id"]))
                break
            if error.status in (400, 404) or error.reasons & {"playlistItemsNotAccessible", "playlistNotFound"}:
                b.page(db, row, [], error=f"Couldn't read playlist {pid}. Please share a public or unlisted playlist.")
                continue
            raise
        videos = (item.get("contentDetails", {}).get("videoId", "") for item in data["items"]
                  if item.get("status", {}).get("privacyStatus") != "private")
        b.page(db, row, [v for v in videos if batch.VIDEO_ID.fullmatch(v)], data.get("nextPageToken"))


def edit_replies(session, channel, db):
    """Only edit a unique, unchanged reply posted by this channel in the original thread."""
    for _ in range(3):
        row = db.execute("""SELECT e.*, r.body,r.sent,r.baseline,q.parent FROM reply_edits e
                            JOIN replies r ON r.id=e.reply JOIN requests q ON q.id=r.request
                            WHERE e.status='pending' ORDER BY e.id LIMIT 1""").fetchone()
        if not row:
            return
        before = row["body"]
        after = before.replace(row["old_url"], row["new_url"])
        status = "updated"
        if before == after:
            status = "skipped"
        elif row["sent"] or row["baseline"] is not None:
            try:
                prior = set(json.loads(row["baseline"] or "[]"))
                matches = {}
                for reply in comment_pages(session, "comments", {"part":"snippet", "parentId":row["parent"]}):
                    data = reply["snippet"]
                    if (data.get("authorChannelId", {}).get("value") != channel
                            or data.get("parentId") != row["parent"] or reply["id"] in prior):
                        continue
                    text = data.get("textOriginal")
                    if text in (before, after):
                        matches[reply["id"]] = text
                if len(matches) == 1:
                    key, text = next(iter(matches.items()))
                    if text == before:
                        api(session, "PUT", "comments", params={"part":"snippet"},
                            json={"id":key, "snippet":{"textOriginal":after}})
                elif not matches and not row["sent"]:
                    # No reply reached YouTube before the original POST was interrupted.
                    status = "unsent"
                else:
                    status = "skipped"
            except YouTubeError as exc:
                if not exc.comment_unavailable:
                    LOG.warning("Replacement reply will retry: %s", exc)
                    return
                status = "skipped"
        else:
            status = "unsent"
        with db:
            if status == "skipped":
                LOG.warning("No unique unchanged replacement reply for row %s", row["reply"])
            else:
                db.execute("UPDATE replies SET body=?,sent=?,baseline=NULL WHERE id=?",
                           (after, int(status == "updated"), row["reply"]))
            db.execute("UPDATE reply_edits SET status=? WHERE id=?", (status, row["id"]))


def feedback(session, channel, db):
    edit_replies(session, channel, db)
    # One reaction per comment and a durable reply outbox. Reconcile an interrupted
    # POST against replies already present before attempting another write.
    for row in db.execute("SELECT * FROM likes WHERE sent=0 ORDER BY rowid LIMIT 2").fetchall():
        try:
            api(session, "PUT", "comments", params={"part": "snippet"},
                json={"id": row["comment"], "snippet": {"viewerRating": "like"}})
        except YouTubeError as error:
            if not error.comment_unavailable:
                LOG.warning("Comment like will retry: %s", error)
                break
        with db:
            db.execute("UPDATE likes SET sent=1 WHERE comment=?", (row["comment"],))
    rows = db.execute("""SELECT replies.*,requests.parent FROM replies
                         JOIN requests ON requests.id=replies.request
                         WHERE sent=0 AND NOT EXISTS (SELECT 1 FROM reply_edits
                            WHERE reply=replies.id AND status='pending') ORDER BY replies.id LIMIT 3""").fetchall()
    for row in rows:
        try:
            matching = {reply["id"] for reply in comment_pages(session, "comments", {
                "part": "snippet", "parentId": row["parent"]})
                if (reply["snippet"].get("authorChannelId") or {}).get("value") == channel
                and (reply["snippet"].get("textOriginal") or reply["snippet"]["textDisplay"]) == row["body"]}
            if row["baseline"] is None:
                with db:
                    db.execute("UPDATE replies SET baseline=? WHERE id=?",
                               (json.dumps(sorted(matching)), row["id"]))
            if row["baseline"] is None or not matching.difference(json.loads(row["baseline"])):
                api(session, "POST", "comments", params={"part": "snippet"},
                    json={"snippet": {"parentId": row["parent"], "textOriginal": row["body"]}})
        except YouTubeError as error:
            if not error.comment_unavailable:
                LOG.warning("Comment reply will retry: %s", error)
                break
        with db:
            db.execute("UPDATE replies SET sent=1 WHERE id=?", (row["id"],))


class AccountedSession:
    def __init__(self, session, meter, source=None):
        self.session = session
        self.meter = meter
        self.source = source

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def request(self, method, url, **kwargs):
        resource = url.split("?")[0].rsplit("/", 1)[-1]
        label = {
            ("GET","channels"): "Channel checks",
            ("GET","commentThreads"): "Comment polling",
            ("GET","comments"): "Reply checks",
            ("PUT","comments"): "Comment likes",
            ("POST","comments"): "Comment replies",
            ("POST","commentThreads"): "Lyric comments",
            ("GET","videos"): "Video checks",
            ("GET","playlists"): "Playlist checks",
            ("GET","playlistItems"): "Playlist reads",
            ("POST","playlistItems"): "Failed additions",
            ("DELETE","playlistItems"): "Failed removals",
        }.get((method, resource), "Other")
        if (method, resource) == ("PUT","comments") and "textOriginal" in kwargs.get("json", {}).get("snippet", {}):
            label = "Replacement replies"
        self.meter.charge(1 if method == "GET" else 50, self.source or label)
        response = self.session.request(method, url, **kwargs)
        if response.status_code in (403, 429) and any(
                key in response.text for key in ("quotaExceeded", "dailyLimitExceeded")):
            self.meter.exhausted()
            LOG.warning("YouTube project quota exhausted, pausing until Pacific midnight")
            raise b.BudgetReached("YouTube project quota exhausted")
        return response


def defer_track(db, item, channel, now):
    """Allow one retry per track while the debugger has no runs left."""
    key = "wait:" + item["video"]
    try:
        status = json.loads((batch.JOBS.parent / "debug-status.json").read_text(encoding="utf-8"))
        resume = int(status.get("resume_at") or 0) + 1
    except (OSError, ValueError, TypeError, AttributeError):
        resume = 0
    retry_at = now + 300
    # The previous wait survives a claim and is cleared when the track finishes.
    if resume > retry_at and b.get(db, key) and not (
            batch.JOBS / item["video"] / f"upload-{channel}.json").exists():
        retry_at = resume
    b.put(db, key, str(retry_at))


def process_or_resume(db, item, args, override, job, meter, config, mode="both"):
    """Called under the job lock. A receipt always wins over a staged render."""
    video = item["video"]
    key = "prepared:" + video
    receipt = job / f"upload-{args.channel}.json"
    saved = b.get(db, key)
    record = None
    if saved and not receipt.exists():
        try:
            candidate = json.loads(saved)
            path = Path(candidate["video"])
            if (candidate["id"] == video and candidate["privacy"] == args.privacy
                    and path.is_file() and batch.file_digest(path).hex() == candidate["sha256"]):
                record = candidate
        except (KeyError, TypeError, ValueError, OSError):
            LOG.warning("Invalid prepared record for %s", video)
    if record is None:
        if saved:
            with db:
                db.execute("DELETE FROM settings WHERE key=?", (key,))
        if mode == "publish":
            # A corrupt or missing render goes back to preparation.
            return None
        args.prepare_only = True
        record = batch.process(video, args, override, job)
        if "url" in record:
            return record
        with db:
            b.put(db, key, json.dumps(record))

    if mode in PREPARERS:
        LOG.info("Prepared %s for publisher", video)
        return None

    # Intake runs independently during long alignment and rendering stages.
    plan = scheduling.schedule(db, meter, config)
    first = b.next_track(db, int(time.time()))
    if (not plan["background" if item["bulk"] else "single"]
            or not first or first["track"] != item["track"]
            or (item["bulk"] and db.execute(
                "SELECT 1 FROM requests WHERE phase='collect' LIMIT 1").fetchone())):
        LOG.info("Prepared %s, waiting for upload capacity or priority", video)
        return None
    meter.charge(1, "Upload channel checks")
    title = record.pop("upload_title")
    print(f"KTV_PUBLISH {video}", flush=True)
    print(f"{record['title']}: uploading as {args.privacy}", flush=True)
    result = batch.publish(record, title, args.channel)
    save_json(receipt, json.dumps(result, ensure_ascii=False))
    with db:
        db.execute("DELETE FROM settings WHERE key=?", (key,))
    return result


PREPARERS = ("prepare", "secondary")
OWNERS = {"secondary": "secondary_track", "publish": "publisher_track"}


def process_backlog(session, config, options, db, meter, verified=False, mode="both"):
    preparing = mode in PREPARERS
    publishing = mode == "publish"
    owner = OWNERS.get(mode, "processing_track")
    channel, failed_id = config["channel"], config["failed"]
    args = SimpleNamespace(
        channel=channel, privacy=DEFAULT_VISIBILITY, replace_upload=False, retry_failed_splits=False,
        nextfire=config.get("nextfire"), chinese_model=config.get("chinese_model"),
        whisper_model=config.get("whisper_model"),
    )
    failed = None
    for _ in range(1 if preparing or publishing else 3):
        plan = scheduling.schedule(db, meter, config)
        meter.floor = plan["floor"]
        if meter.remaining() < meter.floor + scheduling.TRACK_UNITS:
            raise b.BudgetReached("reserving capacity for polling and feedback")
        if not publishing and not housekeeping.ready(batch.JOBS.parent):
            break
        item = b.claim(db, int(time.time()), preparing=preparing or (not publishing and not plan["background"]),
                       parallel=preparing or publishing, owner=owner, publishing=publishing)
        if item is None:
            break
        video = item["video"]
        job = batch.JOBS / video
        try:
            cached = (job / f"upload-{channel}.json").is_file()
            if publishing and not plan["background" if item["bulk"] else "single"]:
                break
            if not cached and (not plan["prepare" if item["bulk"] else "single"]
                               or (item["author"] == "system:auto" and not publishing
                                   and not b.get(db, "prepared:" + video)
                                   and not housekeeping.buffer_open(batch.JOBS.parent))):
                LOG.info("Upload deferred: %s", plan["reason"])
                break
            if item["bulk"] and not cached:
                meter.floor += scheduling.VIEWER_UNITS
            if not verified:
                verify_channel(session, channel)
                verified = True
            job.mkdir(parents=True, exist_ok=True)
            with FileLock(str(job / "job.lock"), timeout=0):
                try:
                    def dispatch_gpu(digest):
                        with db:
                            b.put(db, "gpu:" + video, digest)
                    if preparing:
                        args.dispatch_gpu = dispatch_gpu
                    record = process_or_resume(db, item, args, options.get(video, {}), job, meter, config, mode)
                    if record is None:
                        break
                except batch.GpuPending as pending:
                    with db:
                        b.put(db, "gpu:" + video, str(pending))
                    LOG.info("Waiting for PC GPU for %s", video)
                    continue
                except batch.TrackTooLong:
                    b.finish(db, item, "too_long", "the source video exceeds the 10-minute limit")
                    continue
                except batch.NeedsAttention as error:
                    reason = "the song needs manual review"
                    if isinstance(error, batch.LyricsNeeded):
                        reason = getattr(error, "public_reason", None) or "we couldn't find reliable lyric timing"
                    save_json(job / "failed-reason.json", json.dumps(reason.capitalize() + "."))
                    if failed is None:
                        verify_playlists(session, channel, [failed_id])
                        failed = playlist_entries(session, failed_id)
                    add_entry(session, video, failed_id, failed)
                    b.finish(db, item, "failed", reason)
                    LOG.warning("Moved %s to Failed: %s", video, error)
                    continue
                published = owned_video(session, channel, youtube_id(record["url"]))
                if (not published or published["status"]["uploadStatus"] != "processed"
                        or published.get("processingDetails", {}).get("processingStatus") != "succeeded"):
                    with db:
                        b.put(db, "wait:" + video, str(int(time.time()) + 100))
                        db.execute("UPDATE requests SET turn=? WHERE id=?", (time.time_ns(), item["id"]))
                    LOG.info("Keeping %s in Queue until YouTube confirms processing", video)
                    continue
                batch.lyric_comment.finish(job, channel, record, session, published)
                if item["retry"] or (job / "failed-reason.json").exists():
                    if failed is None:
                        verify_playlists(session, channel, [failed_id])
                        failed = playlist_entries(session, failed_id)
                    for entry in failed.get(video, []):
                        api(session, "DELETE", "playlistItems", expected=204, params={"id": entry})
                    failed.pop(video, None)
                credit = record.get("cover_lyric_credit")
                note = f"We used lyrics credited to {credit} and timed them to your cover." if credit else ""
                b.finish(db, item, "completed", reason=note, url=record["url"], flagged=record.get("sweep_flags"))
                try:
                    housekeeping.confirm(job, channel, record)
                except OSError as error:
                    LOG.warning("Could not mark completed media for cleanup: %s", error)
            LOG.info("Completed %s: %s", video, record["url"])
        except TRACK_ERRORS as error:
            LOG.warning("Queue track %s remains pending. Ending this run: %s", video, error)
            # Yield to another requester on the next run, without losing this song.
            with db:
                db.execute("UPDATE requests SET turn=? WHERE id=?", (time.time_ns(), item["id"]))
                defer_track(db, item, channel, int(time.time()))
            if "uploadLimitExceeded" in str(error):
                scheduling.reject(db, channel)
            if any(word in str(error) for word in ("quotaExceeded", "dailyLimitExceeded")):
                meter.exhausted()
            break
        finally:
            meter.floor = plan["floor"]
            with db:
                db.execute("DELETE FROM settings WHERE key=?", (owner,))


def run_cycle(session, config, options, mode="both"):
    channel = config["channel"]
    with closing(b.open_db(batch.JOBS, channel)) as db:
        meter = b.Meter(db, config.get("daily_units", 8500))
        session = AccountedSession(session, meter)
        try:
            if b.get(db, "quota_stop") == meter.day():
                LOG.warning("YouTube project quota exhausted, waiting for Pacific midnight")
                return
            if mode != "intake":
                with db:
                    # Reclaim only our own interrupted turn under the service lock.
                    db.execute("DELETE FROM settings WHERE key=?", (OWNERS.get(mode, "processing_track"),))
            if mode not in ("intake", "publish"):
                with db:
                    for key, in db.execute("SELECT key FROM settings WHERE key LIKE 'gpu:%'").fetchall():
                        provider = options.get(key[4:], {}).get("stem_provider")
                        if (os.getenv("KTV_GPU_REMOTE") != "1"
                                or split.provider_name(provider) != "mel-band"):
                            db.execute("DELETE FROM settings WHERE key=?", (key,))
            if mode in PREPARERS:
                from discovery import admit
                plan = scheduling.schedule(db, meter, config)
                if b.next_track(db, int(time.time()), preparing=True, parallel=True) is None:
                    if not admit(batch.JOBS.parent, db, channel, plan, parallel=True):
                        if mode == "prepare" and not db.execute(
                                "SELECT 1 FROM requests WHERE phase IN ('collect','ready')").fetchone():
                            from catalogue import run_one
                            run_one(config, db, meter, session)
                        return
            if mode == "publish" and not b.buffered(db):
                return
            if mode == "process":
                plan = scheduling.schedule(db, meter, config)
                from discovery import admit
                if (b.next_track(db, int(time.time()), preparing=not plan["background"]) is None
                        and not admit(batch.JOBS.parent, db, channel, plan)):
                    from catalogue import run_one
                    run_one(config, db, meter, session)
                    LOG.info("No ready tracks")
                    return
            if mode in ("both", "intake"):
                verify_channel(session, channel)
                scan(session, channel, db)
            meter.floor = max(0, int(config.get("poll_reserve", 1600)))
            if mode in ("both", "intake"):
                expand(session, db, config)
                feedback(session, channel, db)
            if mode != "intake":
                process_backlog(session, config, options, db, meter, verified=mode == "both", mode=mode)
            if mode == "both":
                feedback(session, channel, db)
        except b.BudgetReached as error:
            LOG.info("Quota pause: %s", error)
        pending = db.execute("""SELECT count(*) FROM tracks t JOIN requests r ON t.request=r.id
                              WHERE r.phase='ready' AND t.result IS NULL""").fetchone()[0]
        LOG.info("Internal backlog: %d queued, %d estimated units remaining", pending, meter.remaining())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mode", choices=("both", "intake", "process", *PREPARERS, "publish"), default="both")
    parser.add_argument("--log", type=Path, help="Append worker output to this file")
    parser.add_argument("--retry-failed", metavar="VIDEO_ID", help="Schedule one reviewed Failed song locally")
    parser.add_argument("--status", action="store_true", help="Print backlog counts without contacting YouTube")
    args = parser.parse_args()
    with ExitStack() as stack:
        if args.log:
            encoding = "utf-8"
            if args.log.is_file():
                with args.log.open("rb") as existing:
                    if existing.read(2) == b"\xff\xfe":
                        encoding = "utf-16-le"
            stream = stack.enter_context(args.log.open("a", encoding=encoding, buffering=1))
            stack.enter_context(redirect_stdout(stream))
            stack.enter_context(redirect_stderr(stream))
        if args.retry_failed or args.status:
            config = json.loads(args.config.read_text(encoding="utf-8-sig"))
            channel = config["channel"]
            if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel):
                parser.error("Invalid channel")
            with closing(b.open_db(batch.JOBS, channel)) as db:
                if args.retry_failed:
                    video = args.retry_failed
                    if not batch.VIDEO_ID.fullmatch(video) or not (batch.JOBS / video / "failed-reason.json").is_file():
                        parser.error("Expected a recorded failure ID")
                    with FileLock(str(batch.JOBS / "playlist-worker.lock"), timeout=0):
                        b.retry_failed(db, video)
                print(json.dumps({
                    "collecting": db.execute("SELECT count(*) FROM requests WHERE phase='collect'").fetchone()[0],
                    "tracks": dict(db.execute("SELECT coalesce(result,'pending'),count(*) FROM tracks GROUP BY result")),
                    "flagged": db.execute("SELECT count(*) FROM tracks WHERE flagged=1").fetchone()[0],
                    "pending_replies": db.execute("SELECT count(*) FROM replies WHERE sent=0").fetchone()[0],
                    "estimated_remaining": b.Meter(db, config.get("daily_units", 8500)).remaining()}))
            return
        run_worker(args.config, parser, args.mode)


def run_worker(config_path, parser, mode="both"):
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not re.fullmatch(r"[A-Za-z0-9_-]+", config["failed"]):
            raise ValueError("Configure the Failed playlist ID")
        if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", config["channel"]):
            raise ValueError("Configure the expected YouTube channel ID")
        options_path = Path(config["options"]) if config.get("options") else None
        options = json.loads(options_path.read_text(encoding="utf-8-sig")) if options_path else {}
        if not isinstance(options, dict) or any(not isinstance(item, dict) for item in options.values()):
            raise ValueError("Options must map video IDs to JSON objects")
        batch.JOBS.mkdir(parents=True, exist_ok=True)
        with ExitStack() as locks:
            for role in ("prepare", "secondary", "publish"):
                if mode in ("both", "process", role):
                    name = "worker" if role == "prepare" else role
                    locks.enter_context(FileLock(str(batch.JOBS / f"playlist-{name}.lock"), timeout=0))
            if mode in ("both", "process", "prepare"):
                housekeeping.prune(batch.JOBS.parent, apply=True)
            if mode in ("both", "intake"):
                locks.enter_context(FileLock(str(batch.JOBS / "comment-intake.lock"), timeout=0))
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE))
            if MANAGE_SCOPE not in (credentials.scopes or ()):
                raise ValueError("Run upload.py auth --renew --manage to authorize playlist changes")
            with AuthorizedSession(credentials) as session:
                run_cycle(session, config, options, mode)
    except (GoogleAuthError, *TRACK_ERRORS) as error:
        parser.exit(1, f"Playlist worker failed: {error}\n")


if __name__ == "__main__":
    main()
