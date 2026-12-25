"""Authorize a local YouTube channel and upload a finished KTV video."""

import argparse
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

from filelock import FileLock
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from oauthlib.oauth2 import OAuth2Error
from requests import RequestException

from ktv import file_digest


SECRETS = Path(__file__).with_name("work") / "secrets"
CLIENT_FILE = SECRETS / "youtube-oauth-client.json"
TOKEN_FILE = SECRETS / "youtube-oauth-token.json"
UPLOADS = SECRETS / "youtube-uploads"
DAILY_UPLOAD_LIMIT = 100
INSERT_LIMIT = 100
UPLOAD_WINDOW_SECONDS = 24 * 60 * 60
UPLOAD_LIMIT_MESSAGE = f"KTV upload limit reached ({DAILY_UPLOAD_LIMIT} uploads in a rolling 24-hour window)"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
REQUEST_CTA = ("Want a karaoke version of a song? Comment a YouTube or YouTube Music link to request it.\n"
               "Like this video and subscribe for more karaoke!")
MANAGE_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
VISIBILITIES = ("private", "unlisted", "public")
DEFAULT_VISIBILITY = "public"
UPLOAD_HOSTS = {"www.googleapis.com", "youtube.googleapis.com", "upload.youtube.com"}
CHUNK_SIZE = 8 * 1024 * 1024
SCOPES = (
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
)


def save_json(path, data):
    pending = path.with_suffix(".tmp")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write(data)
    pending.replace(path)


def api_diagnostic(response):
    try:
        error = response.json().get("error", {})
        reasons = [item.get("reason", "") for item in error.get("details", []) + error.get("errors", [])]
    except (ValueError, AttributeError, TypeError):
        reasons = []
    reason = next((value for value in reasons if isinstance(value, str)
                   and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value)), "")
    return f"HTTP {response.status_code}" + (f" ({reason})" if reason else "")


def verify_channel(session, expected):
    response = session.get("https://www.googleapis.com/youtube/v3/channels",
                           params={"part": "snippet", "mine": "true"},
                           timeout=30, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"YouTube channel verification returned {api_diagnostic(response)}")
    channels = response.json()["items"]
    if [channel["id"] for channel in channels] != [expected]:
        actual = ", ".join(channel["id"] for channel in channels) or "none"
        raise ValueError(f"Expected channel {expected}. The consent selected {actual}.")
    return channels[0]["snippet"]["title"]


def authenticate(expected, renew, manage=False):
    scopes = SCOPES + (MANAGE_SCOPE,) if manage else SCOPES
    SECRETS.mkdir(parents=True, exist_ok=True)
    with FileLock(str(SECRETS / "youtube-oauth.lock"), timeout=0):
        if TOKEN_FILE.is_file() and not renew:
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE))
        else:
            client = json.loads(CLIENT_FILE.read_text(encoding="utf-8-sig"))
            if "installed" not in client:
                raise ValueError("Expected a Desktop app OAuth client JSON")
            flow = InstalledAppFlow.from_client_config(
                client, scopes, autogenerate_code_verifier=True,
            )
            print("Complete Google consent in the browser and select the KTV channel.", flush=True)
            credentials = flow.run_local_server(
                host="127.0.0.1", port=0, open_browser=True,
                authorization_prompt_message="", timeout_seconds=240,
                success_message="Consent received. Return to KTV Maker for channel verification.",
                prompt="select_account consent",
            )
        if not set(scopes).issubset(credentials.granted_scopes or credentials.scopes or ()):
            raise ValueError("Google consent is missing a requested YouTube permission. Run auth --renew.")
        with AuthorizedSession(credentials) as session:
            title = verify_channel(session, expected)
        save_json(TOKEN_FILE, credentials.to_json())
    return title


def valid_session_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in UPLOAD_HOSTS
            or parts.port not in {None, 443} or parts.username or parts.password):
        raise ValueError("YouTube returned an unexpected resumable upload host")
    return url


def resume_offset(response, total):
    if response.status_code != 308:
        if response.status_code in {404, 410}:
            raise ValueError("The upload session expired. Check YouTube Studio before starting a new upload.")
        raise ValueError(f"YouTube upload returned {api_diagnostic(response)}. Rerun to resume.")
    received = response.headers.get("Range")
    if not received:
        return 0
    match = re.fullmatch(r"bytes=0-(\d+)", received)
    if not match or int(match[1]) >= total - 1:
        raise ValueError("YouTube returned an invalid byte range")
    return int(match[1]) + 1


def upload_times(channel, directory=None, *, exclude=None):
    """One timestamp per video, including uncertain final PUTs until reconciled."""
    directory = UPLOADS if directory is None else directory
    stamps = {}
    for path in directory.glob(f"{channel}-*.json"):
        if path == exclude:
            continue
        state = json.loads(path.read_text(encoding="utf-8"))
        if video_id := state.get("video_id"):
            stamp = state.get("uploaded_at") or path.stat().st_mtime
            stamps[video_id] = min(stamps.get(video_id, stamp), stamp)
        elif state.get("final_chunk_at"):
            stamps[path] = state["final_chunk_at"]
    return sorted(stamps.values())


def recent_uploads(channel, directory=None, *, exclude=None):
    cutoff = time.time() - UPLOAD_WINDOW_SECONDS
    return sum(t > cutoff for t in upload_times(channel, directory, exclude=exclude))


def inserts_left(directory, day):
    path = directory / "insert-count.json"
    if not path.exists():
        return INSERT_LIMIT
    state = json.loads(path.read_text(encoding="utf-8"))
    return INSERT_LIMIT - (state["used"] if state["day"] == day else 0)


def reserve_insert(directory):
    # Project-wide. A failed POST costs a call too. Session probes and PUTs do not.
    with FileLock(str(directory / "insert-count.lock"), timeout=15):
        day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        left = inserts_left(directory, day)
        if left <= 0:
            raise ValueError("Local daily upload initiation budget reached")
        save_json(directory / "insert-count.json", json.dumps(dict(day=day, used=INSERT_LIMIT-left+1)))


def upload_video(session, video, channel, metadata, directory, replaces=None):
    size = video.stat().st_size
    if size == 0:
        raise ValueError("The video file is empty")
    digest = file_digest(video).hex()
    directory.mkdir(parents=True, exist_ok=True)
    generation = f"-after-{replaces}" if replaces else ""
    state_path = directory / f"{channel}-{digest}{generation}.json"
    with FileLock(str(directory / f"{channel}-upload.lock"), timeout=0), FileLock(str(state_path.with_suffix(".lock")), timeout=0):
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        if state and state["metadata"] != metadata:
            raise ValueError("This video already has an upload record with different metadata")
        if state.get("video_id"):
            return state["video_id"]
        if recent_uploads(channel, directory, exclude=state_path) >= DAILY_UPLOAD_LIMIT:
            raise ValueError(UPLOAD_LIMIT_MESSAGE)

        def put(url, data, content_range):
            return session.put(url, data=data, headers={
                "Content-Type": "video/mp4", "Content-Range": content_range,
            }, timeout=120, allow_redirects=False)

        if state.get("session_url"):
            url = valid_session_url(state["session_url"])
            response = put(url, b"", f"bytes */{size}")
            offset = resume_offset(response, size) if response.status_code not in {200, 201} else size
        else:
            reserve_insert(directory)
            response = session.post(
                UPLOAD_URL, params={"part": "snippet,status", "uploadType": "resumable"},
                json=metadata, headers={"X-Upload-Content-Length": str(size),
                                        "X-Upload-Content-Type": "video/mp4"},
                timeout=30, allow_redirects=False,
            )
            if response.status_code not in {200, 201} or not response.headers.get("Location"):
                raise ValueError(f"YouTube declined to start the upload ({api_diagnostic(response)})")
            url = valid_session_url(response.headers["Location"])
            state = {"metadata": metadata, "session_url": url}
            save_json(state_path, json.dumps(state))
            offset = 0

        with video.open("rb") as data:
            while offset < size:
                data.seek(offset)
                chunk = data.read(min(CHUNK_SIZE, size - offset))
                if not chunk:
                    raise ValueError("Video changed on disk during upload")
                if offset + len(chunk) == size:
                    # Reserve the slot before a final PUT whose response could be lost.
                    state["final_chunk_at"] = time.time()
                    save_json(state_path, json.dumps(state))
                response = put(url, chunk, f"bytes {offset}-{offset + len(chunk) - 1}/{size}")
                if response.status_code in {200, 201}:
                    break
                next_offset = resume_offset(response, size)
                if not offset < next_offset <= offset + len(chunk):
                    raise ValueError("YouTube returned an unexpected upload offset. Rerun to recheck.")
                offset = next_offset
                print(f"Uploaded {offset / size:.0%}", flush=True)

        item = response.json()
        video_id = item["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            raise ValueError("YouTube returned an invalid video ID")
        save_json(state_path, json.dumps({"metadata": metadata, "video_id": video_id,
                                         "uploaded_at": time.time()}))
        if item.get("snippet", {}).get("channelId") not in {None, channel}:
            raise ValueError("YouTube returned an unexpected channel for the uploaded video")
        return video_id


def owned_video(session, channel, video_id):
    response = session.get(VIDEOS_URL, params={"id": video_id, "part": "snippet,status,processingDetails"},
                           timeout=30, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"YouTube video verification returned {api_diagnostic(response)}")
    items = response.json()["items"]
    if not items:
        return None
    if len(items) != 1 or items[0]["id"] != video_id or items[0]["snippet"]["channelId"] != channel:
        raise ValueError("YouTube video does not belong to the expected channel")
    return items[0]


def with_request_cta(description):
    if REQUEST_CTA in description:
        return description
    return (description.rstrip() + "\n\n" + REQUEST_CTA).lstrip()


def backfill_request_descriptions(session, channel):
    def get(resource, **params):
        response = session.get(VIDEOS_URL.rsplit("/", 1)[0] + "/" + resource, params=params,
                               timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError(f"YouTube {resource} listing returned {api_diagnostic(response)}")
        return response.json()

    channels = get("channels", part="contentDetails", id=channel)["items"]
    playlist = channels[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    params = {"part": "contentDetails", "playlistId": playlist, "maxResults": 50}
    skipped = 0
    while True:
        page = get("playlistItems", **params)
        for entry in page["items"]:
            video_id = entry["contentDetails"]["videoId"]
            video = owned_video(session, channel, video_id)
            if not video or video["status"]["privacyStatus"] == "private":
                continue
            snippet = video["snippet"]
            original = snippet.get("description", "")
            description = with_request_cta(original)
            if description == original:
                continue
            if len(description.encode("utf-8")) > 5000:
                print(f"Skipped {video_id}: description has insufficient room for the request prompt.")
                skipped += 1
                continue
            fields = ("title", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage")
            update = {key: snippet[key] for key in fields if key in snippet}
            update["description"] = description
            response = session.put(VIDEOS_URL, params={"part": "snippet"},
                                   json={"id": video_id, "snippet": update},
                                   timeout=30, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError(f"YouTube description update for {video_id}: {api_diagnostic(response)}")
            if response.json()["snippet"]["description"] != description:
                raise ValueError(f"YouTube did not confirm the description for {video_id}")
            print(f"Updated https://www.youtube.com/watch?v={video_id}", flush=True)
        if not page.get("nextPageToken"):
            if skipped:
                raise ValueError(f"{skipped} descriptions require manual editing")
            return
        params["pageToken"] = page["nextPageToken"]


def set_visibility(session, channel, video_id, privacy):
    video = owned_video(session, channel, video_id)
    if video is None:
        raise ValueError("Video was not found on the expected channel")
    status = video["status"]
    if status["privacyStatus"] == privacy:
        return
    update = {key: status[key] for key in ("embeddable", "publicStatsViewable", "license")
              if key in status}
    update["privacyStatus"] = privacy
    response = session.put(VIDEOS_URL, params={"part": "status"},
                           json={"id": video_id, "status": update},
                           timeout=30, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"YouTube visibility update returned {api_diagnostic(response)}")
    if response.json()["status"]["privacyStatus"] != privacy:
        raise ValueError(f"YouTube did not set this video to {privacy}")


def deprecate(session, item):
    suffix = " (deprecated)"
    snippet = item["snippet"]
    title = snippet["title"]
    if title.rstrip().lower().endswith(suffix):
        return
    if len(title + suffix) > 100:
        raise ValueError("Previous title is too long to append (deprecated) without truncation")
    fields = ("categoryId", "description", "tags", "defaultLanguage", "defaultAudioLanguage")
    update = {key: snippet[key] for key in fields if key in snippet}
    update["title"] = title + suffix
    response = session.put(VIDEOS_URL, params={"part": "snippet"},
                           json={"id": item["id"], "snippet": update},
                           timeout=30, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"YouTube title update returned {api_diagnostic(response)}")
    if response.json()["snippet"]["title"] != update["title"]:
        raise ValueError("YouTube did not confirm the deprecated title")


def retire_video(session, channel, old_id, new_id, privacy=None, *, preserve=False):
    if old_id == new_id:
        raise ValueError("Replacement and old video IDs must differ")
    for _ in range(20):
        new = owned_video(session, channel, new_id)
        if new:
            processing = new.get("processingDetails", {}).get("processingStatus")
            status = new["status"]
            if processing in {"failed", "terminated"} or status["uploadStatus"] in {"failed", "rejected", "deleted"}:
                raise ValueError("The replacement failed YouTube processing")
            if processing == "succeeded" and status["uploadStatus"] == "processed":
                if privacy and status["privacyStatus"] != privacy:
                    raise ValueError(f"Replacement visibility must be {privacy} before removal")
                break
        time.sleep(10)
    else:
        raise ValueError("The replacement is still processing. Rerun to finish the replacement.")

    old = owned_video(session, channel, old_id)
    if preserve:
        if not old:
            raise ValueError("Cannot mark the previous upload deprecated because it is missing")
        return deprecate(session, old)
    if old is None:
        return
    response = session.delete(VIDEOS_URL, params={"id": old_id}, timeout=30, allow_redirects=False)
    if response.status_code != 204:
        raise ValueError(f"YouTube removal returned {api_diagnostic(response)}. Rerun to resume.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    authorize = commands.add_parser("auth", help="Authorize and verify the channel")
    authorize.add_argument("--channel", required=True, help="Expected YouTube channel ID")
    authorize.add_argument("--renew", action="store_true", help="Request fresh Google consent")
    authorize.add_argument("--manage", action="store_true", help="Request permission to delete superseded videos")
    publish = commands.add_parser("upload", help="Upload or resume one MP4")
    publish.add_argument("video", type=Path)
    publish.add_argument("--channel", required=True, help="Expected YouTube channel ID")
    publish.add_argument("--title", required=True)
    publish.add_argument("--description", default="")
    publish.add_argument("--privacy", choices=VISIBILITIES, default=DEFAULT_VISIBILITY)
    publish.add_argument("--replaces", help="Previous video ID for resumable replacement uploads")
    retire = commands.add_parser("retire", help="Remove a superseded video after verifying its replacement")
    retire.add_argument("--channel", required=True)
    retire.add_argument("--preserve", action="store_true", help="Keep the old video and mark its title deprecated")
    retire.add_argument("--old", required=True)
    retire.add_argument("--replacement", required=True)
    retire.add_argument("--privacy", choices=VISIBILITIES)
    visibility = commands.add_parser("visibility", help="Set visibility on an existing video")
    visibility.add_argument("video_id")
    visibility.add_argument("--channel", required=True)
    visibility.add_argument("--privacy", choices=VISIBILITIES, required=True)
    backfill = commands.add_parser("request-descriptions", help="Add the request prompt to published uploads")
    backfill.add_argument("--channel", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", args.channel):
        parser.error("Enter a valid YouTube channel ID")
    ids = ([args.old, args.replacement] if args.command == "retire"
           else [getattr(args, "video_id", None), getattr(args, "replaces", None)])
    if any(video_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) for video_id in ids):
        parser.error("Enter valid YouTube video IDs")
    try:
        if args.command == "auth":
            title = authenticate(args.channel, args.renew, args.manage)
            print(f"Authorized YouTube channel {title} ({args.channel}).")
        elif args.command in {"retire", "visibility", "request-descriptions"}:
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE))
            if MANAGE_SCOPE not in (credentials.scopes or ()):
                raise ValueError("This operation requires Google consent. Run upload.py auth --renew --manage.")
            with AuthorizedSession(credentials) as session:
                verify_channel(session, args.channel)
                if args.command == "retire":
                    retire_video(session, args.channel, args.old, args.replacement, args.privacy, preserve=args.preserve)
                elif args.command == "visibility":
                    set_visibility(session, args.channel, args.video_id, args.privacy)
                    print(f"https://www.youtube.com/watch?v={args.video_id} is {args.privacy}")
                else:
                    backfill_request_descriptions(session, args.channel)
        else:
            video = args.video.resolve(strict=True)
            if not video.is_file() or video.suffix.lower() != ".mp4":
                raise ValueError("Choose a local MP4 file")
            if not args.title.strip() or len(args.title) > 100:
                raise ValueError("Enter a title between 1 and 100 characters")
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE))
            with AuthorizedSession(credentials) as session:
                verify_channel(session, args.channel)
                metadata = {
                    "snippet": {"title": args.title, "description": with_request_cta(args.description),
                                "categoryId": "10"},
                    "status": {"privacyStatus": args.privacy},
                }
                video_id = upload_video(session, video, args.channel, metadata, UPLOADS, args.replaces)
            print(f"https://www.youtube.com/watch?v={video_id}")
    except (RequestException, GoogleAuthError, OAuth2Error, AttributeError) as error:
        parser.exit(1, f"YouTube operation failed ({type(error).__name__}). "
                       "Retry the upload to resume, or run auth --renew if consent expired.\n")
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"YouTube operation failed: {error}\n")


if __name__ == "__main__":
    main()
