"""Read-only service checks. Never put raw provider responses in the status file."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import mel_band
import split
from upload import TOKEN_FILE, save_json

ROOT = Path(__file__).resolve().parent
STATUS = ROOT / "work/health.json"


def command(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def assess(lines, timer, running_for, result, free_gib, now):
    issues = set()
    if not timer:
        issues.add("worker timer stopped or disabled")
    if free_gib < 4:
        issues.add("disk critical, queue paused")
    elif free_gib < 8:
        issues.add("disk below 8 GiB")
    events = []
    for line in lines:
        when, _, message = line.partition(" ")
        try:
            events.append((float(when), message.lower()))
        except ValueError:
            continue
    successes = [stamp for stamp, msg in events if "finished ktv-worker.service" in msg]
    last = max(successes, default=0)
    if running_for is not None:
        if running_for > 7200:
            issues.add("worker running for more than two hours")
    elif now - last > 600:
        issues.add("no successful run in ten minutes")
    if result != "success":
        issues.add("worker execution failed")
    # A cycle can exit successfully even if a provider interrupted queue processing.
    starts = [t for t, m in events if "starting ktv-worker.service" in m]
    since = starts[-1] if starts else last
    if running_for is not None and len(starts) > 1:
        since = starts[-2]
    for stamp, msg in events:
        if stamp < since:
            continue
        if any(s in msg for s in ("invalid_grant", "token has been expired", "unauthorized", "http 401")):
            issues.add("authorization failed")
        if any(s in msg for s in ("not a bot", "sign in to confirm", "http error 403", "cookies are no longer valid")):
            issues.add("source download blocked")
        if "remains pending. ending this run" in msg or "will retry:" in msg:
            issues.add("queue or comment processing interrupted")
        if "playlist worker failed" in msg:
            issues.add("worker execution failed")
        if "youtube project quota exhausted" in msg:
            issues.add("YouTube project quota exhausted")
    # Ignore deliberate holds for oversized songs and daily upload limits.
    pending = {}
    for stamp, msg in events:
        match = re.search(r"keeping ([a-z0-9_-]{11}) in queue until", msg)
        if match:
            pending.setdefault(match[1], []).append(stamp)
    if any(times[-1] >= since and times[-1] - times[0] > 3600 for times in pending.values()):
        issues.add("YouTube processing pending over an hour")
    return issues, last


def session_checks():
    issues = set()
    if not TOKEN_FILE.is_file():
        issues.add("channel credentials missing")
    try:
        if split.provider_name() == "lalal":
            split.license_key()
        elif os.getenv("KTV_GPU_REMOTE") != "1" and (
                not mel_band.PYTHON.is_file() or not all((mel_band.MODELS / f).is_file() for f in mel_band.FILES)):
            issues.add("Mel-Band runtime or weights missing")
    except ValueError as error:
        issues.add(str(error))
    session = os.environ.get("KTV_YOUTUBE_COOKIES")
    if not session or not Path(session).is_file():
        issues.add("download session missing")
    else:
        try:
            from yt_dlp import YoutubeDL
            from yt_dlp.extractor.youtube import YoutubeIE
            # Local cookie inspection only. Never save a modified cookie jar.
            client = YoutubeDL({"cookiefile": session, "quiet": True}, auto_init=False)
            if not YoutubeIE(client).is_authenticated:
                issues.add("download login cookies missing or expired")
        except Exception:
            issues.add("download session unreadable")
    return issues


def snapshot(previous, issues, now, last, free):
    active = {key: previous.get("active", {}).get(key, now) for key in sorted(issues)}
    history = previous.get("history", [])
    if set(active) != set(previous.get("active", {})):
        history = (history + [{"at": now, "issues": sorted(active)}])[-48:]
    return dict(checked_at=now, last_success=last, free_gib=round(free, 2),
                active=active, history=history)


def service_health(name, now, free):
    props = command("systemctl", "--user", "show", name + ".service",
                    "-p", "ActiveState", "-p", "Result", "-p", "InactiveExitTimestampMonotonic")
    values = dict(row.split("=", 1) for row in props.splitlines())
    running = None
    if values["ActiveState"] in ("active", "activating"):
        running = time.monotonic() - int(values["InactiveExitTimestampMonotonic"]) / 1e6
    timer = all(subprocess.run(["systemctl", "--user", verb, "--quiet", name + ".timer"],
                               timeout=10).returncode == 0 for verb in ("is-active", "is-enabled"))
    lines = command("journalctl", "--user", "-b", "-u", name + ".service",
                    "-o", "short-unix", "-n", "2000", "--no-pager")
    return assess(lines.replace(name+".service", "ktv-worker.service").splitlines(),
                  timer, running, values["Result"], free, now)


def failed_items():
    """Read only Failed. Count the request against the shared daily budget."""
    import hashlib
    from contextlib import closing
    import backlog
    import playlist_worker as worker

    config = json.loads((ROOT / "work/playlist-worker.json").read_text(encoding="utf-8-sig"))
    with closing(backlog.open_db(worker.batch.JOBS, config["channel"])) as db:
        meter = backlog.Meter(db, config.get("daily_units", 8500))
        credentials = worker.Credentials.from_authorized_user_file(str(TOKEN_FILE))
        with worker.AuthorizedSession(credentials) as session:
            entries = worker.playlist_entries(worker.AccountedSession(session, meter, "Failed polling"), config["failed"])
    return {hashlib.sha256(item.encode()).hexdigest(): video
            for video, items in entries.items() for item in items}


def publish_events(previous, state, failed):
    """Retain transitions for PCs that were asleep. Never expose journal text."""
    if failed is None:
        failed = previous.get("failed", {})
    state["failed"] = failed
    events = previous.get("events", [])
    serial = previous.get("serial", 0)
    for group in ("failed", "active"):
        before = previous.get(group, {})
        current = state[group]
        for key in sorted(set(before) | set(current)):
            if key in current and current[key] == before.get(key):
                continue
            serial += 1
            value = current.get(key, before.get(key)) if group == "failed" else key
            events.append([serial, group, key in current, value])
    state.update(serial=serial, events=events[-256:])


def main():
    now = int(time.time())
    free = shutil.disk_usage(ROOT).free / 1024**3
    issues, last = service_health("ktv-worker", now, free)
    intake, last_intake = service_health("ktv-intake", now, free)
    issues.update("comment intake: " + reason for reason in intake if not reason.startswith("disk "))
    issues.update(session_checks())
    previous = json.loads(STATUS.read_text()) if STATUS.is_file() else {}
    try:
        failed = failed_items()
    except Exception as exc:
        print("Failed playlist unavailable:", type(exc).__name__)
        issues.add("Failed playlist check unavailable")
        failed = None
    state = snapshot(previous, issues, now, last, free)
    publish_events(previous, state, failed)
    state["last_intake"] = last_intake
    state["cloud_debugger"] = (STATUS.parent / "secrets/cloud-debug.json").is_file()
    save_json(STATUS, json.dumps(state))
    print("KTV health:", sorted(issues) or "healthy", "free GiB:", state["free_gib"])


if __name__ == "__main__":
    main()
