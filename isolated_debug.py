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
    result = subprocess.run(["/usr/local/bin/codex", "exec", "--skip-git-repo-check", "--ephemeral",
                             "--sandbox", "workspace-write", "--json", "-"], cwd=repo,
                            input=prompt, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=1500, check=True)
    usage = {}
    answer = ""
    for line in result.stdout.splitlines():
        event = json.loads(line)
        if event["type"] == "turn.completed":
            usage = event.get("usage", {})
        if event.get("type") == "item.completed" and event["item"]["type"] == "agent_message":
            answer = event["item"]["text"]
    updates = {}
    for path in repo.rglob("*.py"):
        if path.is_symlink() or not path.resolve().is_relative_to(repo) or path.stat().st_size > 200000:
            raise ValueError("Unexpected file")
        name = path.relative_to(repo)
        if original.get(name) != path.read_bytes():
            updates[str(name)] = path.read_text()
    print(json.dumps(dict(files=updates, answer=answer, usage=usage)))
