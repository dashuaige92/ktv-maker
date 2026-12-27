"""SSH forced command on Oracle, outbound CUDA client on Windows."""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import threading

from filelock import FileLock
import split
from ktv import audio_duration, file_digest

WORK = Path(__file__).resolve().parent / "work"
MODEL = split.PROVIDERS["mel-band"]
LIMIT = 128 * 1024 * 1024


def send(stream, path):
    size = path.stat().st_size
    if not 0 < size <= LIMIT:
        raise ValueError("Invalid audio size")
    stream.write(f"{size} {file_digest(path).hex()}\n".encode())
    stream.write(path.read_bytes())
    stream.flush()


def receive(stream, path):
    size, digest = stream.readline(100).decode().split()
    size = int(size)
    if not 0 < size <= LIMIT:
        raise ValueError("Invalid audio size")
    data = stream.read(size)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Incomplete or corrupt audio")
    path.write_bytes(data)
    return digest


PENDING = """SELECT s.key,s.value FROM settings s WHERE s.key LIKE 'gpu:%'
    AND EXISTS (SELECT 1 FROM tracks t JOIN requests r ON t.request=r.id
        WHERE s.key='gpu:'||t.video AND t.result IS NULL AND r.phase='ready')"""


def serve(db, reader, writer, work=WORK):
    # Rotate before transfer so a failed job cannot stall other songs.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(PENDING + " ORDER BY s.rowid LIMIT 1").fetchone()
        if not row:
            return
        key, pending = row
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", row)
    video = key[4:]
    if not re.fullmatch(r"[\w-]{11}", video, re.ASCII):
        raise ValueError("Invalid video")
    model, separator, digest = pending.partition(":")
    if not separator:
        model, digest = MODEL, pending
    names = split.GPU_STEMS.get(model)
    if not names or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid GPU request")
    source = work / "sources" / (video + ".m4a")
    if not source.exists() or file_digest(source).hex() != digest:
        with db:
            db.execute("DELETE FROM settings WHERE key=? AND value=?", row)
        return
    root = work / "stems"
    root.mkdir(exist_ok=True)
    dest = root / f"{digest}-{model}"
    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp)
        if not all((dest / name).is_file() for name in names):
            writer.write(f"{model} {video}\n".encode())
            send(writer, source)
            duration = audio_duration(source)
            for name in names:
                path = folder / name
                receive(reader, path)
                with path.open("rb") as stem:
                    magic = stem.read(4)
                if magic != b"fLaC" or abs(audio_duration(path) - duration) > 1:
                    raise ValueError("Invalid stem format or duration")
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path,
                                "-f", "null", "-"], check=True, timeout=90)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(PENDING + " AND s.key=? AND s.value=?", row).fetchone():
                return
            if folder.joinpath(names[0]).exists():
                dest.mkdir(exist_ok=True)
                for name in names:
                    (folder / name).replace(dest / name)
            db.execute("DELETE FROM settings WHERE key=?", (key,))


def client(command):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            header = proc.stdout.readline(128)
            if header:
                model, video = header.decode().split()
                names = split.GPU_STEMS.get(model)
                if not names or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
                    raise ValueError("Model version mismatch")
                logging.info("Starting %s", video)
                with TemporaryDirectory(dir=WORK, prefix=f"gpu-{video}-") as tmp:
                    folder = Path(tmp)
                    source = folder / "source.m4a"
                    receive(proc.stdout, source)
                    split.local_split(source, folder, model=model)
                    for name in names:
                        send(proc.stdin, folder / name)
            proc.stdin.close()
            if proc.wait(timeout=210):
                raise RuntimeError(proc.stderr.read(1024).decode(errors="replace"))
            if header:
                logging.info("Returned %s", video)
            return bool(header)
        finally:
            if proc.poll() is None:
                proc.kill()


def clean_interrupted(command):
    # Only the sole tray client can own these temporary directories. A hard
    # shutdown can bypass TemporaryDirectory.__exit__ after a valid transfer.
    for folder in WORK.glob("gpu-*-*"):
        match = re.fullmatch(r"gpu-([A-Za-z0-9_-]{11})-[a-z0-9_]{8}", folder.name)
        source = folder / "source.m4a"
        if not match or not source.is_file() or source.resolve() != source:
            continue
        digest = file_digest(source).hex()
        query = f"cleanup-v1 {match[1]} {digest}"
        response = subprocess.run([*command[:-1], query], capture_output=True, timeout=30,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if response.returncode or response.stdout.strip() != b"release":
            continue
        for path in folder.rglob("*.flac"):
            if path.resolve() == path:
                path.unlink()
        source.unlink()
        logging.info("Cleaned interrupted transfer for %s", match[1])


def listen(host, stop=None):
    stop = stop or threading.Event()
    failed = False
    ssh = Path.home() / ".ssh"
    command = ["ssh.exe", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={ssh / 'ktv-oracle.pending'}",
               "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=15",
               "-i", ssh / "ktv-gpu", host, "serve"]
    with FileLock(str(WORK / "gpu-client.lock"), timeout=0):
        check_at = 0
        while not stop.is_set():
            if time.monotonic() >= check_at:
                check_at = time.monotonic() + 600
                try:
                    clean_interrupted(command)
                except (OSError, subprocess.SubprocessError):
                    logging.exception("Deferred GPU cleanup")
            try:
                received = client(command)
                if failed:
                    logging.info("Connected")
                    failed = False
                if not received:
                    stop.wait(3)
            except Exception:
                logging.exception("GPU exchange failed")
                failed = True
                stop.wait(45)


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        if os.environ.get("SSH_ORIGINAL_COMMAND") == "inference-v1":
            from gpu_inference import relay
            relay()
            raise SystemExit
        channel = json.loads((WORK / "playlist-worker.json").read_text())["channel"]
        original = os.environ.get("SSH_ORIGINAL_COMMAND", "")
        if original.startswith("cleanup-v1"):
            import housekeeping
            query = re.fullmatch(r"cleanup-v1 ([A-Za-z0-9_-]{11}) ([0-9a-f]{64})", original)
            if query and housekeeping.gpu_release(WORK, channel, *query.groups()):
                print("release")
            raise SystemExit
        db_path = WORK / "playlist-jobs" / f"backlog-{channel}.sqlite3"
        connection = sqlite3.connect(db_path.as_uri() + "?mode=rw", uri=True, timeout=15)
        for _ in range(30):
            if connection.execute(PENDING).fetchone():
                serve(connection, sys.stdin.buffer, sys.stdout.buffer)
                break
            time.sleep(3)
    else:
        logging.basicConfig(filename=WORK / "gpu-client.log", level=logging.INFO,
                            format="%(asctime)s %(message)s")
        listen(sys.argv[1])
