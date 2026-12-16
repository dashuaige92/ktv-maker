"""Conservative subscription guard. Percentages belong to the whole account."""
import json
import logging
import subprocess
import time
from contextlib import contextmanager
from upload import save_json


class QuotaPaused(Exception):
    pass


def weekly(exe):
    messages = [{"id": 0, "method": "initialize", "params": {"clientInfo": {
        "name": "ktv_monitor", "version": "1"}}},
        {"method": "initialized"},
        {"id": 1, "method": "account/rateLimits/read", "params": {}}]
    # Keep stdin open while the app server services the account request.
    import threading
    command = exe if isinstance(exe, list) else [exe]
    with subprocess.Popen([*command, "app-server"], cwd="/tmp" if isinstance(exe, list) else None,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        timer = threading.Timer(25, proc.kill)
        timer.start()
        try:
            for request in messages:
                proc.stdin.write(json.dumps(request)+"\n")
                proc.stdin.flush()
                if "id" not in request:
                    continue
                for line in proc.stdout:
                    response = json.loads(line)
                    if response.get("id") == request["id"]:
                        break
                else:
                    raise QuotaPaused("No account meter")
            limits = response.get("result", {}).get("rateLimits") or {}
            for name in ("primary", "secondary"):
                window = limits.get(name) or {}
                if (window.get("windowDurationMins") == 10080 and
                        isinstance(window.get("resetsAt"), int) and window["resetsAt"] > time.time()
                        and type(window.get("usedPercent")) is int and 0 <= window["usedPercent"] <= 100):
                    return window["resetsAt"], window["usedPercent"]
            raise QuotaPaused("Weekly meter unavailable")
        finally:
            timer.cancel()
            proc.kill()


def account(state, reset, used):
    if state.get("reset") != reset:
        state = dict(reset=reset, charged=0)
    if "before" in state:
        state["charged"] += max(0, used-state.pop("before"))
    state.update(account=used, limit=30, at=time.time())
    return state


@contextmanager
def guard(path, exe):
    def sample():
        try:
            return weekly(exe)
        except (OSError, ValueError, KeyError) as exc:
            raise QuotaPaused("Could not read weekly usage") from exc
    state = account(json.loads(path.read_text()) if path.exists() else {}, *sample())
    if state["charged"] >= 30 or state["account"] >= 100:
        save_json(path, json.dumps(state))
        raise QuotaPaused("Weekly threshold reached")
    state["before"] = state["account"]
    save_json(path, json.dumps(state))
    try:
        yield
    finally:
        try:
            save_json(path, json.dumps(account(state, *sample())))
        except QuotaPaused:
            logging.warning("Pending quota measurement will be reconciled next run")
