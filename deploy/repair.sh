#!/usr/bin/env bash
# Forced SSH command for the incident relay. No general shell access.
set -euo pipefail
cd "$HOME/ktv-maker"
read -ra args <<< "$SSH_ORIGINAL_COMMAND"
[[ ${#args[@]} -ge 2 ]]
sha=${args[0]}
[[ $sha = inspect || $sha =~ ^[a-f0-9]{40}$ ]]
for pair in "${args[@]:1}"; do
  [[ $pair =~ ^[A-Za-z0-9_-]{11}=[0-9]+$ ]]
done
if [[ $sha != inspect ]]; then
  git fetch -q origin main
  test "$(git rev-parse origin/main)" = "$sha"
  git show "$sha:deploy/release.sh" | bash -se -- "$sha" >&2
fi
exec .venv/bin/python repair_jobs.py "${args[@]}"
