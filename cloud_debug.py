"""Server-side repair supervisor. Only an explicitly enabled ChatGPT login may run repairs."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from auto_repair import allowed, repair
from monitor import read, ROOT, ID
from upload import save_json
import re
from weekly import guard, QuotaPaused
from inference_usage import record

CONFIG = ROOT / "secrets/cloud-debug.json"
STATE = ROOT / "cloud-state.json"


PREFIX = ["sudo", "-n", "-u", "ktv-debug", "-H", "--", "env", "-i",
          "HOME=/var/lib/ktv-debug", "PATH=/opt/ktv-debug/bin:/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"]
CODEX = [*PREFIX, "/usr/local/bin/codex"]


def check_login():
    login = subprocess.run([*CODEX, "login", "status"], cwd="/tmp", capture_output=True, timeout=20)
    if login.returncode or b"logged in using chatgpt" not in (login.stdout + login.stderr).lower():
        raise QuotaPaused("Oracle debugger requires a ChatGPT login")


def isolated(repo, prompt, check=False):
    source = subprocess.check_output(["git", "archive", "HEAD"], cwd=repo)
    script = Path("isolated_debug.py").read_text()
    command = [*PREFIX, "/usr/bin/python3", "-I", "-c", script]
    if check:
        command.append("--check")
    payload = json.dumps(prompt.replace(str(repo), "WORK_FOLDER")).encode()+b"\n"+source
    result = subprocess.run(command, cwd="/tmp", input=payload, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=1600)
    if result.returncode:
        raise RuntimeError("Isolated debugger failed")
    return json.loads(result.stdout)


def status(label, state):
    save_json(ROOT / "debug-status.json", json.dumps(dict(status=label, at=time.time(),
              resume_at=state.get("resume_at"),
              runs=len(state.get("starts", [])), usage=state.get("usage", {}))))


def pending(data, state):
    return {s["id"]: s["attempt"] for s in data["songs"] if s["status"] == "Failed"
            and s.get("attempt") and s["listed"] and (not s.get("retry") or s.get("automatic_retry"))
            and re.fullmatch(ID, s["id"]) and state.get("done", {}).get(s["id"]) != s["attempt"]}


def main():
    state = read(STATE)
    state["starts"] = [t for t in state.get("starts", []) if t > time.time()-604800]
    config = read(CONFIG)
    if config.get("auth") != "chatgpt" or config.get("api_billing_approved"):
        return status("Off · subscription not configured", state)
    if type(config.get("weekly_runs")) is not int or not 1 <= config["weekly_runs"] <= 100:
        return status("Set weekly run limit", state)
    state.pop("resume_at", None)
    if len(state["starts"]) >= config["weekly_runs"]:
        state["resume_at"] = sorted(state["starts"])[-config["weekly_runs"]] + 604800
    data = read(ROOT / "dashboard.json")
    if time.time()-data.get("at", 0)>90:
        return status("Awaiting fresh data", state)
    try:
        check_login()
    except QuotaPaused as exc:
        return status(str(exc), state)
    selected = pending(data, state)
    if not selected:
        return status("Weekly run limit" if state.get("resume_at") else "Ready", state)
    batch = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()[:16]
    rounds = state.setdefault("rounds", {})
    previous = rounds.get(batch, {})
    round_number = previous.get("number", 0)
    workspace = f"{batch}-{round_number}" if round_number else batch
    # A saved proposal can finish verification without another model call.
    folder = ROOT / ("repair-" + workspace)
    if len(state["starts"]) >= config["weekly_runs"] and not any(
            (folder / name).is_file() for name in ("proposal.txt", "verified.json")):
        return status("Weekly run limit", state)

    def propose(repo, prompt, receipt):
        if len(state["starts"]) >= config["weekly_runs"]:
            raise QuotaPaused("Weekly run limit")
        with guard(ROOT / "week.json", CODEX):
            state["starts"].append(time.time())
            if len(state["starts"]) == config["weekly_runs"]:
                state["resume_at"] = min(state["starts"]) + 604800
            save_json(STATE, json.dumps(state))
            status("Investigating", state)
            if previous:
                prompt += "\nPrevious investigation outcome: " + previous["outcome"]
            transcript = receipt.with_name(f"conversation-{time.time_ns()}.json")
            conversation = dict(prompt=prompt, started_at=time.time(), messages=[], status="Reply pending")
            save_json(transcript, json.dumps(conversation))
            try:
                output = isolated(repo, prompt)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                conversation.update(status="Invocation interrupted", finished_at=time.time())
                save_json(transcript, json.dumps(conversation))
                raise
            conversation.update(prompt=output.get("prompt", prompt), finished_at=time.time(),
                                messages=output.get("messages", [output["answer"]]),
                                usage=output.get("usage", {}),
                                status="Invocation interrupted" if output.get("interrupted") else "Reply received")
            save_json(transcript, json.dumps(conversation))
            if output.get("interrupted"):
                raise RuntimeError("Codex invocation interrupted")
            record("debugger", output.get("usage"))
        state["usage"] = output.get("usage", {})
        save_json(STATE, json.dumps(state))
        files = output["files"]
        if files and not allowed(files):
            raise ValueError("Unexpected edit")
        for name, source in files.items():
            path = repo / name
            if not path.resolve().is_relative_to(repo.resolve()) or path.is_symlink():
                raise ValueError("Invalid path")
            path.write_text(source)
        save_json(receipt, output["answer"])
    try:
        result = repair("local", ROOT.resolve(), workspace, list(selected), propose)
    except QuotaPaused as exc:
        return status(str(exc), state)
    except Exception:
        status("Repair blocked", state)
        raise
    fixes = read(ROOT / "resolutions.json")
    for v in selected:
        if not result.startswith("Verified Oracle release"):
            fixes[v] = result[:500]
    save_json(ROOT / "resolutions.json", json.dumps(fixes))
    if result.startswith("Verified Oracle release") or result == "No matching live failures.":
        state.setdefault("done", {}).update(selected)
        rounds.pop(batch, None)
    else:
        rounds[batch] = dict(number=round_number + 1, outcome=result[:500])
    save_json(STATE, json.dumps(state))
    status("Weekly run limit" if state.get("resume_at") else "Ready", state)


if __name__ == "__main__":
    if "--check" in sys.argv:
        print(isolated(Path.cwd(), "check", True))
    else:
        main()
