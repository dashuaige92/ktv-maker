#!/usr/bin/env bash
# Run from the worker checkout, passing the accepted commit, never a floating ref.
set -euo pipefail
umask 077
cd "$HOME/ktv-maker"
[[ $1 =~ ^[a-f0-9]{40}$ ]]
exec 8>work/release.lock
flock -n 8
git fetch -q origin main
test "$(git rev-parse origin/main)" = "$1"
test "$(git branch --show-current)" = main
git merge-base --is-ancestor HEAD "$1"
git diff --quiet HEAD
export PATH="$PWD/.venv/bin:$PATH"
stage=$(mktemp -d)
trap 'rm -r -- "$stage"' EXIT
git archive "$1" | tar -x -C "$stage"
(
 cd "$stage"
 python -m pip check
 python -c 'import batch,playlist_worker,upload,split,align,lyric_timing,lyric_ocr'
 # Check the worker's own ChatGPT sign-in and fonts before changing the live checkout.
 env -u OPENAI_API_KEY -u CODEX_API_KEY PATH="$HOME/ktv-maker/.venv/bin:/usr/local/bin:/usr/bin:/bin" \
   python -c 'import astra_lyrics,interleaved; interleaved.Guides(); astra_lyrics.require_chatgpt()'
 if test -d tests; then python -m unittest discover -s tests; fi
 systemd-analyze --user verify deploy/ktv-*.service deploy/ktv-*.timer
)
# Preserve the timer's next deadline and never interrupt active processing.
exec 9>work/playlist-jobs/playlist-worker.lock
flock -w 2400 9
exec 6>work/playlist-jobs/playlist-secondary.lock
flock -w 2400 6
exec 5>work/playlist-jobs/playlist-publish.lock
flock -w 600 5
exec 7>work/playlist-jobs/comment-intake.lock
flock -w 15 7
git diff --quiet HEAD
git merge --ff-only "$1"
install -m 644 deploy/ktv-*.service deploy/ktv-*.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
flock -u 7
flock -u 5
flock -u 6
flock -u 9
systemctl --user enable --now ktv-secondary.timer ktv-publish.timer
systemctl --user is-active ktv-secondary.timer ktv-publish.timer
systemctl --user enable ktv-monitor.service
systemctl --user restart ktv-monitor.service
systemctl --user enable --now ktv-ops.timer ktv-debug.timer ktv-public.timer
systemctl --user enable --now ktv-intake.timer
systemctl --user is-active ktv-intake.timer
systemctl --user enable --now ktv-health.timer
systemctl --user is-active ktv-health.timer
systemctl --user is-enabled ktv-worker.timer
systemctl --user is-active ktv-worker.timer
git rev-parse HEAD
