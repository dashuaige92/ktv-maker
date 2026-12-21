"""Run one explicitly selected catalogue upgrade during an idle processing cycle."""
import json
import logging
import re
import time
from types import SimpleNamespace

from filelock import FileLock

import backlog
import batch
import housekeeping
import split
from ktv import file_digest
from upload import DAILY_UPLOAD_LIMIT, recent_uploads, save_json, owned_video

LOG = logging.getLogger(__name__)


def run_one(config, db, meter, session):
    channel = config["channel"]
    path = batch.JOBS / f"reupload-{channel}.json"
    if not path.exists():
        return
    plan = json.loads(path.read_text(encoding="utf8"))
    now = int(time.time())
    if not plan.get("active") or now < int(backlog.get(db, "channel_pause") or 0):
        return
    if recent_uploads(channel) >= DAILY_UPLOAD_LIMIT or not housekeeping.ready(batch.JOBS.parent):
        return
    meter.floor = max(0, int(config.get("poll_reserve", 1600)))
    for video, entry in plan["songs"].items():
        if entry.get("status") in ("done", "blocked") or entry.get("retry_at", 0) > now:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
            raise ValueError("Invalid catalogue source")
        job = batch.JOBS / video
        receipt = job / f"upload-{channel}.json"
        pending = receipt.with_suffix(".replacement.json")
        with FileLock(str(job / "job.lock"), timeout=0):
            try:
                old = json.loads(receipt.read_text(encoding="utf8"))
                if old["id"] != video or old.get("privacy", "public") != "public":
                    raise ValueError("Unexpected catalogue receipt")
                if not pending.exists() and old["url"] != entry["previous"]:
                    # A restart after publication must never create another generation.
                    entry.update(status="done", url=old["url"])
                    save_json(path, json.dumps(plan, ensure_ascii=False))
                    continue
                if not pending.exists():
                    if meter.remaining() < meter.floor + 131:
                        return
                    live = owned_video(session, channel, batch.youtube_id(old["url"]))
                    if not live or live["status"]["privacyStatus"] != "public":
                        raise ValueError("Current public upload not found")
                    if len(live["snippet"]["title"] + " (deprecated)") > 100:
                        raise ValueError("Previous title would exceed 100 characters")
                    audio = batch.SOURCES / (video + ".m4a")
                    provider = split.provider_name(entry["options"].get("stem_provider"))
                    stems = batch.JOBS.parent / "stems" / f"{file_digest(audio).hex()}-{split.PROVIDERS[provider]}"
                    for name in ("backing-track.flac", "lead-vocal.flac"):
                        if not (stems / name).is_file():
                            raise ValueError("Required cached audio missing")
                # Reserve the title update, lyric comment, channel and processing checks.
                meter.charge(130, "Catalogue reuploads (reserved)")
                args = SimpleNamespace(channel=channel, privacy="public", reupload=True,
                    replace_upload=False, retry_failed_splits=False, nextfire=config.get("nextfire"),
                    chinese_model=config.get("chinese_model"), whisper_model=config.get("whisper_model"))
                LOG.info("Reuploading %s with the interleaved layout", video)
                record = batch.process(video, args, dict(entry["options"], layout="interleaved"), job)
                if record["url"] == entry["previous"]:
                    raise ValueError("No layout change")
                batch.lyric_comment.finish(job, channel, record)
                entry.update(status="done", url=record["url"])
                entry.pop("error", None)
                LOG.info("Reuploaded %s at %s", video, record["url"])
            except (ValueError, OSError, KeyError) as exc:
                error = str(exc)
                if "uploadLimitExceeded" in error:
                    with db:
                        backlog.put(db, "channel_pause", str(int(time.time())+86400))
                elif "quotaExceeded" in error or "dailyLimitExceeded" in error:
                    meter.exhausted()
                else:
                    tries = entry.get("attempts", 0)+1
                    entry.update(attempts=tries, error=error[:300], retry_at=int(time.time())+600,
                                 status="blocked" if tries >= 3 else "waiting")
                LOG.warning("Catalogue reupload deferred for %s: %s", video, error[:200])
            save_json(path, json.dumps(plan, ensure_ascii=False))
            return
    if all(e.get("status") in ("done","blocked") for e in plan["songs"].values()):
        plan["active"] = False
        save_json(path, json.dumps(plan, ensure_ascii=False))
