"""Executed as the dedicated ktv-debug user. Only receives public source and a bounded prompt."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

with tempfile.TemporaryDirectory() as folder:
    repo = Path(folder)
    prompt = json.loads(sys.stdin.buffer.readline()).replace("WORK_FOLDER", folder)
    with tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read())) as archive:
        archive.extractall(repo, filter="data")
    original = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*.py")}
    if "--check" in sys.argv:
        print(json.dumps({"checked": len(original)}))
        sys.exit()
    try:
        result = subprocess.run(["/usr/local/bin/codex", "exec", "--skip-git-repo-check", "--ephemeral",
                                 "--sandbox", "workspace-write", "--json", "-"], cwd=repo,
                                input=prompt, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=1500)
        stdout, interrupted = result.stdout, bool(result.returncode)
    except subprocess.TimeoutExpired as exc:
        stdout, interrupted = (exc.stdout or b"").decode("utf-8", errors="replace"), True
    usage = {}
    answer = ""
    messages = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            interrupted = True
            messages.append(dict(role="CLI error", text="Incomplete JSON event"))
            continue
        kind = event.get("type")
        if kind == "turn.completed":
            usage = event.get("usage", {})
        elif kind in ("error", "turn.failed"):
            error = event.get("error", {})
            messages.append(dict(role="CLI error", text=event.get("message") or error.get("message", kind)))
            if kind == "turn.failed":
                interrupted = True
        elif kind == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message":
                answer = item["text"]
                messages.append(dict(role="Codex", text=answer))
            elif item["type"] in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                messages.append(dict(role=item["type"], text=json.dumps(item, ensure_ascii=False, indent=2)))
    receipt = dict(prompt=prompt, answer=answer, usage=usage, messages=messages)
    if interrupted:
        print(json.dumps(dict(receipt, files={}, interrupted=True)))
        sys.exit()
    updates = {}
    for path in repo.rglob("*.py"):
        if path.is_symlink() or not path.resolve().is_relative_to(repo) or path.stat().st_size > 200000:
            messages.append(dict(role="Supervisor", text="Unexpected file"))
            print(json.dumps(dict(receipt, files={}, interrupted=True)))
            sys.exit()
        name = path.relative_to(repo)
        if original.get(name) != path.read_bytes():
            updates[str(name)] = path.read_text()
    print(json.dumps(dict(receipt, files=updates)))
