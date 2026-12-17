# Working on KTV Maker

Start with PROJECT_STATE.md. Prefer the bounded status command and targeted README sections. Keep durable changes in the handoff and avoid repeated status polling.

- Read the pipeline design in README.md and take one scoped issue at a time. Record the input contract and acceptance checks on the issue before implementing a new stage.
- Use a separate branch or worktree per issue. Keep pull requests small and mention the stage touched, how to reproduce the check, and which external calls were mocked or exercised.
- Run the local preview from README.md for rendering changes. Exercise both the success path and an interrupted or repeated run for state changes.
- Use generated audio and authored test lyrics for shared fixtures. Keep working media, API keys, OAuth tokens, and provider credentials out of Git.
- Check the existing job identity and stage state before making calls that spend credits or publishing a video. Exercise live integrations only when authorized for the task.

Once a GitHub remote is available, use issues for each milestone. A coordinator can assign ready issues to workers, using issue ownership and per-issue branches to avoid duplicate work. Workers can return changes via draft PRs. Standing issue monitoring needs a configured trigger and connected GitHub access.

When the user accepts local changes, review and stage only the intended files, run the relevant checks, commit, fast-forward GitHub main and deploy that exact commit to Oracle without a second approval. Use deploy/publish.ps1 or the equivalent Git and SSH steps in README.md. Verify the timer and a subsequent cycle. Never run the Windows scheduler alongside the cloud worker.
