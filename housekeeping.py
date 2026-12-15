"""Prune only media acknowledged by the playlist worker after YouTube processing."""
import argparse
import json
import logging
from pathlib import Path
import re
import shutil
import time

from filelock import FileLock, Timeout
from ktv import file_digest
from upload import save_json

GIB = 1024**3
DAY = 86400
LOG = logging.getLogger(__name__)


def free_bytes(root):
    return shutil.disk_usage(root).free


def confirm(job, channel, record):
    # Never infer success from a render or upload attempt alone.
    if record.get("status") != "uploaded" or record.get("id") != job.name:
        return
    marker = job / f"processed-{channel}.json"
    data = {k: record[k] for k in ("id", "url", "video", "sha256") if k in record}
    if len(data) != 4:
        return
    data["ocr"] = {}
    for suffix in ("mp4", "webm", "mkv"):
        source = job / ("ocr-source." + suffix)
        if source.is_file() and not source.is_symlink():
            data["ocr"][source.name] = file_digest(source).hex()
    save_json(marker, json.dumps(data))


def prune(root, *, apply=False, now=None):
    # Caller holds playlist-worker.lock. Only release files whose bytes still
    # match the confirmation. A crash midway can safely resume next time.
    now = time.time() if now is None else now
    age = DAY if free_bytes(root) < 8 * GIB else 7 * DAY
    jobs = root / "playlist-jobs"
    total = 0
    if jobs.is_symlink():
        return 0
    for marker in jobs.glob("*/processed-UC*.json"):
        job = marker.parent
        if job.is_symlink() or marker.is_symlink() or not re.fullmatch(r"[A-Za-z0-9_-]{11}", job.name):
            continue
        try:
            if marker.stat().st_mtime > now - age:
                continue
            with FileLock(str(job / "job.lock"), timeout=0):
                failure = job / "failed-reason.json"
                if any(job.glob("*.replacement.json")) or (
                        failure.exists() and failure.stat().st_mtime >= marker.stat().st_mtime):
                    continue
                receipt = job / marker.name.replace("processed-", "upload-", 1)
                data = json.loads(marker.read_text("utf-8"))
                current = json.loads(receipt.read_text("utf-8"))
                if (current.get("status") != "uploaded" or data["id"] != job.name
                        or any(current[k] != data[k] for k in ("id", "url", "video", "sha256"))):
                    continue
                video = Path(data["video"])
                if (video.parent.parent != root or video.name != "karaoke.mp4"
                        or not re.fullmatch("[0-9a-f]{64}", video.parent.name)
                        or video.parent.is_symlink()):
                    continue
                targets = [(video, data["sha256"])]
                for name, digest in data["ocr"].items():
                    if name in ("ocr-source.mp4", "ocr-source.webm", "ocr-source.mkv"):
                        targets.append((job / name, digest))
                for path, digest in targets:
                    if path.is_symlink() or not path.is_file():
                        continue
                    info = path.stat()
                    if info.st_mtime > now - age or file_digest(path).hex() != digest:
                        continue
                    if apply:
                        path.unlink()
                    total += info.st_size
                    LOG.info("%s %s", "Pruned" if apply else "Eligible", path)
        except Timeout:
            continue
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            LOG.warning("Skipped cleanup for %s: %s", job.name, error)
    return total


def ready(root):
    if free_bytes(root) < 8 * GIB:
        prune(root, apply=True)
    if free_bytes(root) < 4 * GIB:
        LOG.warning("Low disk space. Leaving Queue untouched until 4 GiB is available.")
        return False
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    root = Path(__file__).resolve().parent / "work"
    with FileLock(str(root / "playlist-jobs/playlist-worker.lock"), timeout=0):
        print(prune(root, apply=args.apply), "bytes")
