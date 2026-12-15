"""Server-side repair supervisor. Inference requires explicit local API enablement."""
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

CONFIG = ROOT / "secrets/cloud-debug.json"
STATE = ROOT / "cloud-state.json"


def isolated(repo, prompt, check=False):
    source = subprocess.check_output(["git", "archive", "HEAD"], cwd=repo)
    script = Path("isolated_debug.py").read_text()
    command = ["sudo", "-n", "-u", "ktv-debug", "-H", "--", "env", "-i",
               "HOME=/var/lib/ktv-debug", "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"]
    command += ["/usr/bin/python3", "-I", "-c", script]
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
              runs=len(state.get("starts", [])), usage=state.get("usage", {}))))


def pending(data, state):
    return {s["id"]: s["attempt"] for s in data["songs"] if s["status"] == "Failed"
            and s.get("attempt") and not s.get("retry") and s["listed"]
            and re.fullmatch(ID, s["id"]) and state.get("done", {}).get(s["id"]) != s["attempt"]}


def main():
    state = read(STATE)
    state["starts"] = [t for t in state.get("starts", []) if t > time.time()-604800]
    config = read(CONFIG)
    if config.get("api_billing_approved") is not True:
        return status("Off · no API billing", state)
    if not 1 <= int(config.get("weekly_runs", 0)) <= 100:
        return status("Set weekly run limit", state)
    data = read(ROOT / "dashboard.json")
    if time.time()-data.get("at", 0)>90:
        return status("Awaiting fresh data", state)
    selected = pending(data, state)
    if not selected:
        return status("Ready", state)
    if len(state["starts"]) >= config["weekly_runs"]:
        return status("Weekly run limit", state)
    batch = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()[:16]
    def propose(repo, prompt, receipt):
        state["starts"].append(time.time())
        save_json(STATE, json.dumps(state))
        status("Investigating", state)
        output = isolated(repo, prompt)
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
        result = repair("local", ROOT.resolve(), batch, list(selected), propose)
    except Exception:
        status("Repair blocked", state)
        raise
    fixes = read(ROOT / "resolutions.json")
    for v in selected:
        if not result.startswith("Verified Oracle release"):
            fixes[v] = result[:500]
    save_json(ROOT / "resolutions.json", json.dumps(fixes))
    state.setdefault("done", {}).update(selected)
    save_json(STATE, json.dumps(state))
    status("Ready", state)


if __name__ == "__main__":
    if "--check" in sys.argv:
        print(isolated(Path.cwd(), "check", True))
    else:
        main()
