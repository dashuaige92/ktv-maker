"""Process a request cycle and mirror unresolved timing flags for review."""

import argparse
from collections import defaultdict
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from itertools import chain
import json
import logging
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

from filelock import FileLock
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from requests import RequestException

import batch
import housekeeping
from lookup import youtube_id
from upload import (DAILY_UPLOAD_LIMIT, DEFAULT_VISIBILITY, MANAGE_SCOPE, TOKEN_FILE,
                    UPLOAD_LIMIT_MESSAGE, api_diagnostic, owned_video, recent_uploads, save_json,
                    verify_channel)


API = "https://www.googleapis.com/youtube/v3/"
PLAYLIST_NAMES = ("requests", "queue", "completed", "failed")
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


def move_entries(session, video, source_items, destination_id, destination_entries):
    add_entry(session, video, destination_id, destination_entries)
    for item in source_items:
        api(session, "DELETE", "playlistItems", expected=204, params={"id": item})


def add_entry(session, video, destination_id, destination_entries, *, allow_duplicate=False):
    if allow_duplicate or video not in destination_entries:
        inserted = api(session, "POST", "playlistItems", params={"part": "snippet"}, json={
            "snippet": {"playlistId": destination_id,
                        "resourceId": {"kind": "youtube#video", "videoId": video}},
        })
        destination_entries.setdefault(video, []).append(inserted["id"])


def add_flagged(session, video, flags, playlist, entries):
    if not playlist or not flags:
        return entries
    if entries is None:
        entries = playlist_entries(session, playlist)
    add_entry(session, video, playlist, entries)
    LOG.info("Flagged %s for sweep review at %s", video,
             ", ".join(f"{flag['start_ms'] / 1000:.2f}s ({flag['kind']})" for flag in flags))
    return entries


def comment_video_ids(text):
    for match in COMMENT_LINK.finditer(text):
        link = match[0].rstrip(".,;:!?)]}’”'")
        link = "https://" + re.sub(r"^https?://", "", link, flags=re.I)
        parts = urlsplit(link)
        host = parts.hostname
        path = parts.path.strip("/").split("/")
        if host != "youtu.be" and len(path) == 2 and path[0] in {"shorts", "live"}:
            link = f"https://www.youtube.com/watch?v={path[1]}"
        elif host == "m.youtube.com":
            link = link.replace(parts.netloc, "www.youtube.com", 1)
        try:
            yield youtube_id(link)
        except ValueError:
            continue


def comment_pages(session, resource, params):
    params = dict(params, maxResults=100, textFormat="plainText")
    while True:
        page = api(session, "GET", resource, params=params)
        yield from page["items"]
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def scan_comment_requests(session, channel, since, until):
    videos = {}
    for thread in comment_pages(session, "commentThreads", {
            "part": "snippet,replies", "allThreadsRelatedToChannelId": channel, "order": "time"}):
        snippet = thread["snippet"]
        if not snippet.get("videoId"):
            continue
        top = snippet["topLevelComment"]
        replies = thread.get("replies", {}).get("comments", [])
        if snippet["totalReplyCount"] > len(replies):
            replies = comment_pages(session, "comments", {"part": "snippet", "parentId": top["id"]})
        for comment in chain((top,), replies):
            detail = comment["snippet"]
            if (detail.get("authorChannelId") or {}).get("value") == channel:
                continue
            published = datetime.fromisoformat(detail["publishedAt"].replace("Z", "+00:00"))
            if since <= published < until:
                videos.update({(comment["id"], video): top["id"]
                               for video in comment_video_ids(detail.get("textOriginal") or detail["textDisplay"])})
    return videos


def import_comment_requests(session, requests_id, requested, videos, state, persist):
    imported = {tuple(submission) for submission in state.get("imported", [])}
    pending = [submission for submission in videos if submission not in imported]
    candidates = list(dict.fromkeys(video for _, video in pending))
    available = set()
    for start in range(0, len(candidates), 50):
        result = api(session, "GET", "videos", params={
            "part": "id", "id": ",".join(candidates[start:start + 50]),
        })
        available.update(item["id"] for item in result["items"])
    count = 0
    for submission in pending:
        comment, video = submission
        if video in available:
            add_entry(session, video, requests_id, requested, allow_duplicate=True)
            imported.add(submission)
            entry = state["feedback"].setdefault(comment, {"parent": videos[submission], "songs": {}})
            entry["songs"].setdefault(video, {})
            state["imported"] = sorted(imported)
            persist()
            count += 1
    return count


def comment_outcome(feedback, video, *, url=None, reason=None, rejected=False):
    changed = False
    for entry in feedback.values():
        song = entry["songs"].get(video)
        if song is None or "message" in song:
            continue
        if url:
            song["message"] = f"Your karaoke request is ready! {url}"
        else:
            song["message"] = (f"We couldn't make karaoke for https://youtu.be/{video} because "
                               f"{reason}. We'll look into it.")
        if rejected:
            song["rejected"] = True
        changed = True
    return changed


def send_comment_feedback(session, channel, feedback, persist, pending, *, likes_only=False):
    for comment, entry in list(feedback.items()):
        if likes_only and not entry.get("acknowledged"):
            try:
                api(session, "PUT", "comments", params={"part": "snippet"},
                    json={"id": comment, "snippet": {"viewerRating": "like"}})
            except TRACK_ERRORS as error:
                if not isinstance(error, YouTubeError) or not error.comment_unavailable:
                    LOG.warning("Comment like will retry for %s: %s", comment, error)
                else:
                    entry["acknowledged"] = True
                    persist()
            else:
                entry["acknowledged"] = True
                persist()
                LOG.info("Liked request comment %s", comment)
        if likes_only:
            continue
        for video, song in list(entry["songs"].items()):
            message = song.get("message")
            if not message or (video in pending and not song.get("rejected")):
                continue
            try:
                matching = {reply["id"] for reply in comment_pages(session, "comments", {
                    "part": "snippet", "parentId": entry["parent"],
                }) if (reply["snippet"].get("authorChannelId") or {}).get("value") == channel
                    and (reply["snippet"].get("textOriginal") or reply["snippet"].get("textDisplay")) == message}
                if "prior_replies" not in song:
                    song["prior_replies"] = sorted(matching)
                    persist()
                if not matching.difference(song["prior_replies"]):
                    api(session, "POST", "comments", params={"part": "snippet"},
                        json={"snippet": {"parentId": entry["parent"], "textOriginal": message}})
            except TRACK_ERRORS as error:
                if not isinstance(error, YouTubeError) or not error.comment_unavailable:
                    LOG.warning("Comment reply will retry for %s / %s: %s", comment, video, error)
                    continue
                LOG.info("Comment thread unavailable for %s / %s", comment, video)
            else:
                LOG.info("Delivered request outcome to %s for %s", comment, video)
            del entry["songs"][video]
            persist()
        if entry.get("acknowledged") and not entry["songs"]:
            del feedback[comment]
            persist()


def run_cycle(session, config, options):
    channel = config["channel"]
    requests_id, queue_id, completed_id, failed_id = (config[name] for name in PLAYLIST_NAMES)
    flagged_id = config.get("flagged")
    verify_channel(session, channel)
    verify_playlists(session, channel, tuple(config[name] for name in PLAYLIST_NAMES)
                     + ((flagged_id,) if flagged_id else ()))
    checkpoint = batch.JOBS / f"comment-scan-{channel}.json"
    until = datetime.now(timezone.utc).replace(microsecond=0)
    state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.is_file() else {}
    state.setdefault("before", (until - timedelta(minutes=5)).isoformat())
    feedback = state.setdefault("feedback", {})

    def persist():
        save_json(checkpoint, json.dumps(state))

    found = None
    try:
        since = datetime.fromisoformat(state["before"])
        found = scan_comment_requests(session, channel, since, until)
    except TRACK_ERRORS as error:
        LOG.warning("Comment scan will retry: %s", error)
    requests = playlist_entries(session, requests_id)
    queue = playlist_entries(session, queue_id)
    completed = playlist_entries(session, completed_id)
    if found is not None:
        try:
            count = import_comment_requests(session, requests_id, requests, found, state, persist)
            state["before"] = until.isoformat()
            state.pop("imported", None)
            persist()
            LOG.info("Comment scan added %d request(s)", count)
        except TRACK_ERRORS as error:
            LOG.warning("Comment requests will retry: %s", error)
    LOG.info("Requests: %d; Queue: %d; Completed: %d", len(requests), len(queue), len(completed))
    pending = set(requests) | set(queue)
    send_comment_feedback(session, channel, feedback, persist, pending, likes_only=True)
    for video, items in requests.items():
        try:
            move_entries(session, video, items, queue_id, queue)
            LOG.info("Accepted request %s", video)
        except TRACK_ERRORS as error:
            LOG.warning("Request %s remains pending. Ending this run: %s", video, error)
            send_comment_feedback(session, channel, feedback, persist, pending)
            return

    args = SimpleNamespace(
        channel=channel, privacy=DEFAULT_VISIBILITY, replace_upload=False, retry_failed_splits=False,
        nextfire=config.get("nextfire"), chinese_model=config.get("chinese_model"),
        whisper_model=config.get("whisper_model"),
    )
    failed = None
    flagged = None
    for video, items in queue.items():
        try:
            if not housekeeping.ready(batch.JOBS.parent):
                break
            if recent_uploads(channel) >= DAILY_UPLOAD_LIMIT:
                LOG.info("%s. Ending Queue processing for this run.", UPLOAD_LIMIT_MESSAGE)
                break
            job = batch.JOBS / video
            job.mkdir(parents=True, exist_ok=True)
            with FileLock(str(job / "job.lock"), timeout=0):
                try:
                    record = batch.process(video, args, options.get(video, {}), job)
                except batch.NeedsAttention as error:
                    reason = ("we couldn't find reliable lyric timing" if isinstance(error, batch.LyricsNeeded)
                              else "the song needs manual review")
                    if comment_outcome(feedback, video, reason=reason):
                        persist()
                    review = job / "sweep-review.json"
                    if flagged_id and review.is_file():
                        flagged = add_flagged(session, video, json.loads(review.read_text(encoding="utf-8")),
                                              flagged_id, flagged)
                    if failed is None:
                        failed = playlist_entries(session, failed_id)
                    save_json(job / "failed-reason.json", json.dumps(reason.capitalize() + "."))
                    move_entries(session, video, items, failed_id, failed)
                    pending.discard(video)
                    LOG.warning("Moved %s to Failed: %s", video, error)
                    continue
                published = owned_video(session, channel, youtube_id(record["url"]))
                if (not published or published["status"]["uploadStatus"] != "processed"
                        or published.get("processingDetails", {}).get("processingStatus") != "succeeded"):
                    LOG.info("Keeping %s in Queue until YouTube confirms processing", video)
                    continue
                flagged = add_flagged(session, video, record.get("sweep_flags", []), flagged_id, flagged)
                if comment_outcome(feedback, video, url=record["url"]):
                    persist()
                move_entries(session, video, items, completed_id, completed)
                pending.discard(video)
                try:
                    housekeeping.confirm(job, channel, record)
                except OSError as error:
                    LOG.warning("Could not mark completed media for cleanup: %s", error)
            LOG.info("Completed %s: %s", video, record["url"])
        except batch.TrackTooLong as error:
            LOG.warning("Queue track %s remains pending: %s", video, error)
            if comment_outcome(feedback, video, reason="the source video exceeds the 10-minute limit",
                               rejected=True):
                persist()
        except TRACK_ERRORS as error:
            LOG.warning("Queue track %s remains pending. Ending this run: %s", video, error)
            break
    send_comment_feedback(session, channel, feedback, persist, pending)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--log", type=Path, help="Append worker output to this file")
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
        run_worker(args.config, parser)


def run_worker(config_path, parser):
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        playlists = [config[name] for name in PLAYLIST_NAMES]
        if config.get("flagged"):
            playlists.append(config["flagged"])
        if len(set(playlists)) != len(playlists) or any(not re.fullmatch(r"[A-Za-z0-9_-]+", pid) for pid in playlists):
            raise ValueError("Configure distinct YouTube playlist IDs")
        if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", config["channel"]):
            raise ValueError("Configure the expected YouTube channel ID")
        options_path = Path(config["options"]) if config.get("options") else None
        options = json.loads(options_path.read_text(encoding="utf-8-sig")) if options_path else {}
        if not isinstance(options, dict) or any(not isinstance(item, dict) for item in options.values()):
            raise ValueError("Options must map video IDs to JSON objects")
        batch.JOBS.mkdir(parents=True, exist_ok=True)
        with FileLock(str(batch.JOBS / "playlist-worker.lock"), timeout=0):
            housekeeping.prune(batch.JOBS.parent, apply=True)
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE))
            if MANAGE_SCOPE not in (credentials.scopes or ()):
                raise ValueError("Run upload.py auth --renew --manage to authorize playlist changes")
            with AuthorizedSession(credentials) as session:
                run_cycle(session, config, options)
    except (GoogleAuthError, *TRACK_ERRORS) as error:
        parser.exit(1, f"Playlist worker failed: {error}\n")


if __name__ == "__main__":
    main()
