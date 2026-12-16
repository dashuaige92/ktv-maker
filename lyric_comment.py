"""Prepare and publish a single interleaved lyric comment for a new batch upload."""

import hashlib
import json
import logging
from pathlib import Path
import re
from urllib.parse import urlencode

from filelock import FileLock
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

import ktv
import upload
from backlog import BudgetReached
from lookup import youtube_id

LOG = logging.getLogger(__name__)
THREADS = "https://www.googleapis.com/youtube/v3/commentThreads"
LIMIT = 10_000


def pronunciation(line, japanese):
    units = ktv.lyric_units(line)
    if not japanese:
        readings = ktv.chinese_readings(units, ktv.chinese_units(units))
        return " ".join(readings.values()) if readings else ""
    from pykakasi import kakasi

    kana = ktv.RUBY.sub(r"\2", line)
    if not ktv.KANA.search(kana) and not ktv.HAN.search(kana):
        return ""
    # Convert a whole phrase before adding spaces so small kana keep their context.
    parts = kakasi().convert(kana)
    return " ".join(p["hepburn"] if ktv.KANA.search(p["orig"]) or ktv.HAN.search(p["orig"])
                    else p["orig"].strip() for p in parts if p["orig"].strip())


def format_lyrics(source, translations=None):
    lines = ["".join(s for _, _, s in cue.segments).strip() for cue in ktv.parse_lrc(source)]
    japanese = any(ktv.KANA.search(line) for line in lines)
    blocks = []
    for line in lines:
        text = ktv.RUBY.sub(r"\1", line)
        reading = pronunciation(line, japanese)
        english = (translations or {}).get(text, "").strip()
        blocks.append("\n".join(dict.fromkeys(s for s in (reading, english, text) if s)))
    return "\n\n".join(blocks).strip()


def prepare(job, lyric, override):
    """Freeze text before upload. The upload receipt stores only its fingerprint."""
    try:
        if override.get("lyric_comment"):
            text = Path(override["lyric_comment"]).read_text(encoding="utf-8-sig").strip()
        else:
            text = format_lyrics(lyric.read_text(encoding="utf-8-sig"), override.get("translations"))
        if not 1 <= len(text) <= LIMIT:
            LOG.warning("Skipping lyric comment with %d characters", len(text))
            return {"status": "invalid_length", "characters": len(text)}
        digest = hashlib.sha256(text.encode()).hexdigest()
        upload.save_json(job / f"lyrics-{digest}.txt", text)
        return {"status": "ready", "sha256": digest, "characters": len(text)}
    except (OSError, ValueError, TypeError, AttributeError, ImportError) as exc:
        LOG.warning("Could not prepare lyric comment (%s)", type(exc).__name__)
        return {"status": "preparation_failed"}


def existing(session, channel, video, text):
    params = {"part": "snippet", "videoId": video, "maxResults": 100, "textFormat": "plainText"}
    while True:
        response = session.get(THREADS, params=params, timeout=30, allow_redirects=False)
        response.raise_for_status()
        page = response.json()
        for thread in page["items"]:
            top = thread["snippet"]["topLevelComment"]
            detail = top["snippet"]
            if (detail.get("authorChannelId", {}).get("value") == channel
                    and detail.get("textOriginal", "").strip() == text):
                return top["id"]
        if not page.get("nextPageToken"):
            return None
        params["pageToken"] = page["nextPageToken"]


def post(session, channel, video, text, path):
    """A lost insert response must only trigger read-only reconciliation."""
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    digest = hashlib.sha256(text.encode()).hexdigest()
    if state and state["sha256"] != digest:
        raise ValueError("Comment text changed for this upload")
    if state.get("id"):
        return state
    if state.get("status") == "sending":
        comment_id = existing(session, channel, video, text)
        if not comment_id:
            LOG.warning("Unconfirmed comment on %s. Review before retrying.", video)
            return state
    else:
        state = {"status": "sending", "sha256": digest}
        upload.save_json(path, json.dumps(state))
        body = {"snippet": {"videoId": video, "topLevelComment": {"snippet": {"textOriginal": text}}}}
        try:
            response = session.request("POST", THREADS, params={"part": "snippet"}, json=body,
                                       timeout=30, allow_redirects=False)
        except BudgetReached:
            # The worker either declined the call or got a definite quota rejection.
            upload.save_json(path, json.dumps({"status": "rejected", "sha256": digest}))
            raise
        if response.status_code not in (200, 201):
            if response.status_code in (400, 401, 403, 404, 429):
                state["status"] = "rejected"
                upload.save_json(path, json.dumps(state))
            raise ValueError(upload.api_diagnostic(response))
        comment_id = response.json()["snippet"]["topLevelComment"]["id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", comment_id):
        raise ValueError("Invalid top-level comment ID")
    url = "https://www.youtube.com/watch?" + urlencode({"v": video, "lc": comment_id})
    state.update(status="posted", id=comment_id, url=url)
    upload.save_json(path, json.dumps(state))
    return state


def finish(job, channel, record, session=None, published=None):
    """Called under the song lock after saving upload success. Ignore legacy receipts."""
    draft = record.get("lyric_comment", {})
    if draft.get("status") != "ready" or record.get("privacy") == "private":
        return
    try:
        video = youtube_id(record["url"])
        digest = draft["sha256"]
        text = (job / f"lyrics-{digest}.txt").read_text(encoding="utf-8")
        if not 1 <= len(text) <= LIMIT or hashlib.sha256(text.encode()).hexdigest() != digest:
            raise ValueError("Invalid lyric comment draft")
        path = job.parent / "lyric-comments" / f"{channel}-{video}.json"
        path.parent.mkdir(exist_ok=True)
        with FileLock(str(path.with_suffix(".lock")), timeout=0):
            result = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if result and result["sha256"] != digest:
                raise ValueError("Comment text changed for this upload")
            if not result.get("id") and session is None:
                credentials = Credentials.from_authorized_user_file(str(upload.TOKEN_FILE))
                if upload.MANAGE_SCOPE not in (credentials.scopes or ()):
                    raise ValueError("Missing YouTube comment consent")
                with AuthorizedSession(credentials) as client:
                    upload.verify_channel(client, channel)
                    item = upload.owned_video(client, channel, video)
                    if not item or item["status"]["privacyStatus"] == "private":
                        return
                    result = post(client, channel, video, text, path)
            elif not result.get("id"):
                if not published or published["id"] != video or published["snippet"]["channelId"] != channel:
                    raise ValueError("Unverified comment destination")
                if published["status"]["privacyStatus"] == "private":
                    return
                result = post(session, channel, video, text, path)
            return result
    except BudgetReached:
        raise
    except Exception as exc:
        LOG.warning("Lyric comment pending for %s (%s). Upload saved.",
                    record.get("url"), type(exc).__name__)
