"""Extract a backing track through LALAL.AI and reuse completed splits."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from ktv import audio_duration, file_digest


API = "https://www.lalal.ai/api/v1/"
PRESETS = {
    "stem": "vocals",
    "splitter": "auto",
    "multivocal": "lead_back",
    "encoder_format": "flac",
}


def license_key() -> str:
    key = os.environ.get("LALAL_LICENSE_KEY", "").strip()
    if not key:
        env_file = Path(__file__).with_name(".env.local")
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8-sig").splitlines():
                name, _, value = line.partition("=")
                if name.strip() == "LALAL_LICENSE_KEY":
                    key = value.strip().strip('"').strip("'")
                    break
    if not key or not key.isascii() or any(char.isspace() for char in key):
        raise ValueError("Set LALAL_LICENSE_KEY in the environment or .env.local")
    return key


def post(endpoint: str, key: str, data, headers: dict | None = None) -> dict:
    if headers is None:
        data = json.dumps(data).encode()
        headers = {"Content-Type": "application/json"}
    request = Request(API + endpoint, data=data, headers={**headers, "X-License-Key": key})
    try:
        with urlopen(request, timeout=45) as response:
            return json.load(response)
    except HTTPError as error:
        raise ValueError(f"LALAL.AI {endpoint} returned HTTP {error.code}") from None


def save_state(path: Path, state: dict) -> None:
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def save_stem(tracks: list[dict], label: str, output: Path, duration: float) -> None:
    if output.is_file():
        return
    url = next((track["url"] for track in tracks if track["label"] == label), None)
    if not url or urlsplit(url).scheme != "https":
        raise ValueError(f"LALAL.AI did not return the requested {label} stem")
    pending = output.with_suffix(".part")
    with urlopen(url, timeout=45) as response, pending.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    if abs(audio_duration(pending) - duration) > 1:
        raise ValueError(f"The returned {label} stem duration differs from the input")
    pending.replace(output)


def split(source: Path, directory: Path, retry_failed: bool, keep_lead: bool = False) -> Path:
    output = directory / "backing-track.flac"
    lead = directory / "lead-vocal.flac"
    if output.is_file() and (not keep_lead or lead.is_file()):
        audio_duration(output)
        if keep_lead:
            audio_duration(lead)
        return output
    key = license_key()
    state_path = directory / "job.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if output.is_file() and not state.get("task_id"):
        raise ValueError("The cached backing track has no saved task ID to retrieve its lead stem")
    if state.get("status") in {"error", "cancelled"}:
        if not retry_failed:
            raise ValueError("The previous split failed. Use --retry-failed to submit a new task.")
        state.pop("task_id", None)
        state.pop("idempotency_key", None)
        state.pop("status", None)
        save_state(state_path, state)

    if not state.get("task_id"):
        if not state.get("source_id") or state["expires"] <= time.time():
            if state.get("idempotency_key"):
                raise ValueError("A prior submission has no task ID and its upload expired. Review it before retrying.")
            with source.open("rb") as audio:
                uploaded = post("upload/", key, audio, {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(source.stat().st_size),
                    "Content-Disposition": f'attachment; filename="source{source.suffix.lower()}"',
                })
            state.update(source_id=uploaded["id"], expires=int(uploaded["expires"]))
            save_state(state_path, state)
        state.setdefault("idempotency_key", str(uuid4()))
        save_state(state_path, state)
        print("Submitting lead/backing vocal split.", flush=True)
        task = post("split/stem_separator/", key, {
            "source_id": state["source_id"], "presets": PRESETS,
            "idempotency_key": state["idempotency_key"],
        })
        state.update(task_id=task["task_id"])
        save_state(state_path, state)

    task_id = state["task_id"]
    deadline = time.monotonic() + 600
    previous = None
    while time.monotonic() < deadline:
        result = post("check/", key, {"task_ids": [task_id]})["result"][task_id]
        status = result["status"]
        if status == "progress":
            progress = result["progress"]
            if progress != previous:
                print(f"Split progress: {progress}%", flush=True)
                previous = progress
            time.sleep(5)
            continue
        if status in {"error", "cancelled"}:
            state["status"] = status
            save_state(state_path, state)
        if status != "success":
            raise ValueError(f"LALAL.AI returned task status {status}")
        tracks = result["result"]["tracks"]
        duration = audio_duration(source)
        save_stem(tracks, "mix_no_lead", output, duration)
        if keep_lead:
            save_stem(tracks, "vocals@0", lead, duration)
        return output
    raise ValueError("The split is still processing. Rerun to resume polling the saved task.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--work-dir", default=Path("work/stems"), type=Path)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--keep-lead", action="store_true", help="Save the lead vocal for lyric alignment")
    args = parser.parse_args()
    try:
        source = args.source.resolve(strict=True)
        if not source.suffix.isascii() or not source.suffix[1:].isalnum():
            raise ValueError("Use an audio file with a standard filename extension")
        fingerprint = file_digest(source).hex()
        directory = args.work_dir.resolve() / f"{fingerprint}-lead-back-auto-flac"
        directory.mkdir(parents=True, exist_ok=True)
        # An OS lock is released automatically when the process exits.
        with (directory / "job.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(split(source, directory, args.retry_failed, args.keep_lead))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Split failed: {error}\n")


if __name__ == "__main__":
    main()
