"""Prune only media acknowledged by the playlist worker after YouTube processing."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import time

from filelock import FileLock, Timeout
from ktv import file_digest
from upload import save_json

GIB = 1024**3
HOUR = 3600
LOG = logging.getLogger(__name__)


def free_bytes(root):
    return shutil.disk_usage(root).free


def buffer_open(root):
    # Filesystem usage includes deferred jobs and counts hard links only once.
    disk = shutil.disk_usage(root)
    return disk.used * 5 < disk.total * 3


def confirm(job, channel, record):
    # Never infer success from a render or upload attempt alone.
    if record.get("status") != "uploaded" or record.get("id") != job.name:
        return
    marker = job / f"processed-{channel}.json"
    data = {k: record[k] for k in ("id", "url", "video", "sha256") if k in record}
    if len(data) != 4:
        return
    source = job.parent.parent / "sources" / (job.name + ".m4a")
    if source.is_file() and not source.is_symlink():
        data["source_sha256"] = file_digest(source).hex()
    data["ocr"] = {}
    for suffix in ("mp4", "webm", "mkv"):
        source = job / ("ocr-source." + suffix)
        if source.is_file() and not source.is_symlink():
            data["ocr"][source.name] = file_digest(source).hex()
    save_json(marker, json.dumps(data))


def protected(jobs):
    pending, renders = set(), set()
    for database in jobs.glob("backlog-*.sqlite3"):
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            pending.update(row[0] for row in db.execute("SELECT video FROM tracks WHERE result IS NULL"))
            for key, value in db.execute("SELECT key,value FROM settings WHERE key LIKE 'prepared:%'"):
                pending.add(key.split(":", 1)[1])
                renders.add(Path(json.loads(value)["video"]))
    return pending, renders


def local(path, root):
    return path.resolve() == path and path.is_relative_to(root) and not path.is_symlink()


def alignment_index(root):
    links, copies = defaultdict(dict), defaultdict(dict)
    base = root / "alignment"
    for path in base.rglob("audio.flac"):
        parts = path.relative_to(base).parts
        if len(parts) < 2 or any(part.startswith("hybrid-") for part in parts[:-1]):
            continue
        directory = base / parts[0]
        if local(path, root) and path.is_file():
            info = path.stat()
            links[info.st_dev, info.st_ino][directory] = path
            if info.st_nlink == 1:  # Alignment fell back to copying.
                copies[file_digest(path)][directory] = path
    return links, copies


def audio_files(root, digest, index):
    links, copies = index
    for folder in (root / "stems").glob(digest + "-*"):
        if not local(folder, root):
            continue
        for path in folder.glob("*.flac"):
            if not local(path, root) or not path.is_file():
                continue
            info = path.stat()
            directories = links[info.st_dev, info.st_ino]
            if copies:
                directories = directories | copies.get(file_digest(path), {})
            for directory, anchor in directories.items():
                # Remove derived mixes and nested aliases before the link
                # identifying this alignment, then the original stem last.
                for alias in directory.rglob("*.flac"):
                    if alias.name in ("mix.flac", "audio.flac", "vocals.flac") and alias != anchor:
                        yield alias
                yield anchor
            yield path


def confirmed_record(root, marker, cutoff):
    job = marker.parent
    if not local(marker, root) or not marker.is_file():
        return None
    confirmed = marker.stat().st_mtime
    failure = job / "failed-reason.json"
    if confirmed > cutoff or any(job.glob("*.replacement.json")) or (
            failure.exists() and failure.stat().st_mtime >= confirmed):
        return None
    receipt = job / marker.name.replace("processed-", "upload-", 1)
    if not local(receipt, root) or len(list(job.glob("upload-UC*.json"))) != 1:
        return None
    data = json.loads(marker.read_text("utf-8"))
    current = json.loads(receipt.read_text("utf-8"))
    if (current.get("status") != "uploaded" or data["id"] != job.name
            or any(current[k] != data[k] for k in ("id", "url", "video", "sha256"))):
        return None
    return data


def gpu_release(root, channel, video, digest):
    jobs = root / "playlist-jobs"
    marker = jobs / video / f"processed-{channel}.json"
    if video in protected(jobs)[0] or not marker.is_file():
        return False
    with FileLock(str(marker.parent / "job.lock"), timeout=0):
        record = confirmed_record(root, marker, time.time() - HOUR)
        return bool(record and record.get("source_sha256") == digest)


def prune(root, *, apply=False, now=None):
    root = root.resolve()
    cutoff = (time.time() if now is None else now) - HOUR
    jobs = root / "playlist-jobs"
    if not local(jobs, root):
        return 0
    try:
        pending, renders = protected(jobs)
    except (sqlite3.Error, ValueError, KeyError, TypeError, OSError) as error:
        LOG.warning("Cannot check active jobs, skipping cleanup: %s", error)
        return 0

    total = 0
    counted = set()
    index = None
    sources = root / "sources"

    def remove(path):
        nonlocal total
        info = path.stat()
        if apply:
            path.unlink()
        inode = info.st_dev, info.st_ino
        if inode not in counted:
            total += info.st_size
            counted.add(inode)
        LOG.info("%s %s", "Pruned" if apply else "Eligible", path)

    for marker in jobs.glob("*/processed-UC*.json"):
        job = marker.parent
        if job.name in pending or not re.fullmatch(r"[A-Za-z0-9_-]{11}", job.name):
            continue
        try:
            if not local(marker, root) or marker.stat().st_mtime > cutoff:
                continue
            with FileLock(str(job / "job.lock"), timeout=0):
                data = confirmed_record(root, marker, cutoff)
                if not data:
                    continue
                confirmed = marker.stat().st_mtime
                targets = []
                channel = marker.stem.removeprefix("processed-")
                records = [data]
                for archive in job.glob(f"previous-{channel}-*.json"):
                    if local(archive, root) and archive.stat().st_mtime <= confirmed:
                        old = json.loads(archive.read_text("utf-8"))
                        if old.get("status") == "uploaded" and old.get("id") == job.name:
                            records.append(old)
                for record in records:
                    video = Path(record["video"])
                    if (video.parent.parent == root and video.name == "karaoke.mp4"
                            and re.fullmatch("[0-9a-f]{64}", video.parent.name) and video not in renders):
                        targets.append((video, record["sha256"]))
                for name, digest in data["ocr"].items():
                    if name in ("ocr-source.mp4", "ocr-source.webm", "ocr-source.mkv"):
                        targets.append((job / name, digest))
                for path, digest in targets:
                    if (path.is_file() and local(path, root) and path.stat().st_mtime <= confirmed
                            and file_digest(path).hex() == digest):
                        remove(path)

                source = sources / (job.name + ".m4a")
                if not source.is_file() or not local(source, root) or source.stat().st_mtime > confirmed:
                    continue
                digest = file_digest(source).hex()
                if data.get("source_sha256", digest) != digest:
                    continue
                # Older markers predate source hashes. The last owner of an
                # identical recording releases its content-addressed stems.
                size = source.stat().st_size
                shared = any(other != source and other.stat().st_size == size
                             and file_digest(other).hex() == digest for other in sources.glob("*.m4a"))
                if not shared:
                    if index is None:
                        index = alignment_index(root)
                    files = list(audio_files(root, digest, index))
                    if any(not local(f, root) or f.stat().st_mtime > confirmed for f in files):
                        continue
                    for path in files:
                        remove(path)
                remove(source)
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
