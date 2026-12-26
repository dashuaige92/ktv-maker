"""Shared admission policy for worker uploads, maintenance and dashboard estimates."""
from datetime import datetime, timedelta
import math
import time

import backlog
import upload

DAY = upload.UPLOAD_WINDOW_SECONDS
VIEWER_UNITS = 2000
TRACK_UNITS = 110


def reject(db, channel):
    """Retain retry history until an upload succeeds, even across worker restarts."""
    now = int(time.time())
    stamps = [t for t in upload.upload_times(channel) if t > now-DAY]
    attempts = failures(db, stamps) + 1
    delay = min(6*3600, 300 * 2**min(7, attempts-1))
    retry = max(now + delay, math.ceil(stamps[0]+DAY)+60 if stamps else now)
    with db:
        backlog.put(db, "channel_pause", str(retry))
        backlog.put(db, "rejected_at", str(now))
        backlog.put(db, "rejections", str(attempts))
        if attempts >= 2 and stamps:
            backlog.put(db, "learned_limit", str(len(stamps)))
            backlog.put(db, "learned_at", str(now))


def failures(db, stamps):
    if stamps and stamps[-1] > int(backlog.get(db, "rejected_at") or 0):
        return 0
    return int(backlog.get(db, "rejections") or 0)


def schedule(db, meter, config, now=None):
    now = time.time() if now is None else now
    stamps = upload.upload_times(config["channel"])
    recent = [t for t in stamps if t > now-DAY]
    total = len(recent)
    cap = upload.DAILY_UPLOAD_LIMIT
    learned = int(backlog.get(db, "learned_at") or 0)
    if learned:
        # Probe five more slots per day of successful operation.
        days = int(max(0, (stamps[-1] if stamps else 0)-learned) // DAY)
        cap = min(cap, int(backlog.get(db, "learned_limit")) + 5*days)
    target = max(1, cap*4//5)
    interval = DAY/target
    # Replay receipts as a virtual clock. Idle time banks at most one turn.
    due = 0
    for stamp in stamps:
        # Never apply a newly reduced limit to months of earlier traffic.
        if learned and stamp < learned-DAY:
            continue
        due = max(stamp, due) + interval
    balance = min(1, 1-math.ceil((due-now)/interval))
    pause = int(backlog.get(db, "channel_pause") or 0)
    left = upload.inserts_left(upload.UPLOADS, meter.day())
    floor = max(0, int(config.get("poll_reserve", 1600)))
    remaining = meter.remaining()
    today = datetime.fromtimestamp(now, backlog.PACIFIC)
    reset = (today + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    holds = []
    if pause > now:
        holds.append((pause, "Channel retry"))
    if total >= cap:
        holds.append((recent[-cap]+DAY, "Rolling upload limit"))
    if left <= 0:
        holds.append((reset, "Daily upload calls"))
    if remaining < floor + TRACK_UNITS or backlog.get(db, "quota_stop") == meter.day():
        holds.append((reset, "General API budget"))
    single = not holds
    if total >= target:
        holds.append((recent[-target]+DAY, "Viewer headroom"))
    if left <= cap-target:
        holds.append((reset, "Viewer upload calls"))
    if remaining < floor + VIEWER_UNITS + TRACK_UNITS:
        holds.append((reset, "Viewer API reserve"))
    prepare = not holds
    if due > now:
        holds.append((due, "Upload pacing"))
    next_at, reason = max(holds, key=lambda h: h[0], default=(now, "Ready"))
    return dict(single=single, prepare=prepare, background=not holds, reason=reason, balance=balance,
                next_at=math.ceil(next_at), expires=math.ceil(recent[0]+DAY) if recent else None,
                pause=pause if pause > now else 0, uploads=total, capacity=cap, target=target,
                protected=min(cap-target, max(0, cap-total), max(0, left)), inserts=left,
                floor=floor)
