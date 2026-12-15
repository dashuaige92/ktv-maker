#!/usr/bin/env bash
# Forced SSH command for the incident relay. No general shell access.
set -euo pipefail
cd "$HOME/ktv-maker"
read -ra args <<< "$SSH_ORIGINAL_COMMAND"
[[ ${#args[@]} -ge 2 ]]
sha=${args[0]}
if [[ $sha == meter ]]; then
  [[ ${#args[@]} == 4 && ${args[1]} =~ ^[0-9]{1,3}$ && ${args[2]} =~ ^[0-9]{1,4}$ && ${args[3]} =~ ^[0-9]{10}$ ]]
  umask 077
  printf '{"account":%s,"charged":%s,"reset":%s,"at":%s}\n' "${args[1]}" "${args[2]}" "${args[3]}" "$(date +%s)" >work/week.pending
  mv work/week.pending work/week.json
  exit 0
fi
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
