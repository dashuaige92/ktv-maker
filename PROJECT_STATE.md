# KTV Maker handoff

Use one fresh conversation per milestone. Read only the relevant README sections after its pipeline design. Update this file when durable decisions change. Keep live numbers in the status command and task history in GitHub issues.

## Audio anchors (#86)

See README for the Latin-script timing gate. Production uses cached Whisper triples without probabilities. No draft transcript fallback. Check logs for Audio anchors and accepted timing, then check the render record separately. Run unittest discovery with test_audio_anchors.py for generated emissions and authored lyrics.

## Sweep timing (#85)

Apply the 250 ms lead only in ktv.sweep_clip when generating ASS for lyrics, readings and romaji. Readings follow their base group proportionally. Leave LRC and verification clocks unchanged.

## Automatic admission (#84)

Future wait deadlines release automatic admission while keeping requests pending. Collection and manual tracks without a future wait retain priority. See test_discovery.py for expiry and repeat admission.

## Vocaloid (#83)

Discovery reserves 90 slots for Vocaloid. Classic anime, deep cuts and franchises each have 270. Use the brief for category deficits and retain overflow for later rotations.

## Debugger conversations (#63)

Keep one private conversation receipt per Oracle repair invocation, including
the prompt with evidence, visible Codex replies, tool events and interruption
status. The dashboard indexes calls by plan and failed attempt and fetches
the transcript on demand. A prepared plan alone does not count as a call.
The private Windows reply archive is indexed by exact attempt separately from
Oracle repair state. The repair relay accepts only the original file digest.

## Dashboard song history (#81, #82)

Show viewer requests in purple and automated songs in slate. Use original request history across retries, favor viewer interest for overlapping sources and leave untraceable songs unknown.

Keep Processing first, followed by Deferred and Rejected, with Completed last. This display order is independent of worker priority and summary cards.

## Decorated video titles (#78)

Check UtaTen's artist results for a row with the exact song and artist before calling external search. This lets the worker resolve an available lyric page when the search provider is rate-limited. Verify the lyric page and recording separately.

When automatic lookup falls back to the video title, try song and artist pairs suggested by quotation, bracket wrappers and field separators. Promote the catalog spelling and credit to the opening card and `Song - Artist | Karaoke` upload title after an exact UtaTen match and successful recording alignment. For other accepted references, a known artist can disambiguate a pair without a UtaTen page. Manual credits and cover attribution keep their existing paths. An isolated retry of `jazrJ1fpryk` found UtaTen page `sz26033103` and aligned 39 cues with the full-vocal stem.

## Media cleanup and automatic queue (#77)

The Oracle worker prunes confirmed media after one hour and pauses new automatic preparation at 60% total filesystem usage. Check actual prepared records separately from disk headroom. The PC stem tray in ktv-full-vocal uses cleanup-v1 over its existing restricted SSH connection for interrupted transfers. Keep that checkout available. See README for retention and dry runs.

## PC inference (#76)

Both Oracle preparers enable KTV_INFERENCE_REMOTE. The Windows login shortcut KTV Inference starts gpu_inference.py from ktv-verify alongside the separate stem tray. Keep this checkout available. Inspect work/inference-client.log there for actual CUDA timings. Oracle retains UtaTen, evidence selection, alignment decisions and uploads. Offline or invalid replies fall back to CPU. See README for setup.

## Concurrent processing (#75)

Oracle runs ktv-worker and ktv-secondary for preparation and ktv-publish for paced uploads. Keep intake separate. The PC remains a GPU client only. Request separation as soon as duration passes validation. Re-resolve lyric references on retry and reuse only successful timing bound to the recording, transcript, reference including ruby, timing code and model inputs. Raw LRC files never qualify. Check all three timers after release.

## Symbol readings (#74)

Use explicit Japanese ruby on digits, Latin letters and symbols in romaji even when a row contains no visible Japanese. Both recording verification and LRC transfer use the same UtaTen ruby parser. Preserve unannotated symbols. Ruby cache v6 refreshes older transfers.

## Opening credits (#73)

Render v6 adds 3 seconds of silence and shifts cues and segments once after parsing. Keep alignment and cached LRCs in recording time. Batch supplies the same credits for the opening card and upload. Only fallback video titles undergo presentation cleanup after matching. Preserve catalog and manual titles. The blurred background remains visible while the credits play. Credits fade out from 1.9 to 2.4 seconds, then album art fades in by the first beat of audio at 3.0 seconds.

## UtaTen priority (#69)

An exact UtaTen title and artist match or a selected UtaTen page controls lyrics and readings. If the mix and full vocals both fail alignment, flag timing for review. Only unconfirmed search hits may be rejected in favor of recording-verified LRC candidates.

## Live discovery (#71)

Oracle work/automatic.enabled gates new admissions from the ranked snapshot.
Up to four automatic songs behind requests and playlists (#72). The worker can render during pacing and checks priority again before publishing. PC research (#70) refreshes
the snapshot. Syncing while enabled affects future public uploads.

## PC curator (#68)

Run curator.py and discovery.py with the maintainer PC project root as working directory.
The live catalogue and initial curator68.json export are under its ignored work/ directory.
Live batch used artist searches plus locally supplied YouTube Music playlist
metadata and individual player checks. The CLI accepts artist/title leads. See README for
fresh lead format, search budget, evidence and refresh semantics. Keep
leads and raw results out of prompts and Git.

## Recording verification (#69)

UtaTen text and ruby go through Whisper on the mix, then full vocals, before LRC candidates. Rebuild line timing from the recording even for supplied or cached LRC. Only the audio/model/language transcript cache can skip transcription. Rebuild Japanese draft readings locally without a second UtaTen lookup. AliVe regression in tests/test_lyric_fallback.py uses authored lines, mock pages and transcript words to check 2人, 1人, nonliteral ruby and romaji. Existing upload receipts still prevent duplicate publishing.

## Discovery preview (#67)

Keep catalogue state on the PC in work/discovery.sqlite3. Start fresh curator
sessions with one discovery.py brief (see README). Keep raw machine transfers
out of prompts. No sample seeds, automated research, publishing or analytics
adjustments in this stage. The private monitor reads a separate preview file.

## Scheduling (#66)

scheduling.py shares receipt-based pacing and quota checks between the worker,
catalogue and private dashboard. Preserve the project insert counter alongside
upload receipts. See README for viewer priority, pacing and retry rules.
Automatic discovery remains a separate milestone.

## Full-vocal lyric fallback (#65)

Within each reference tier, try the original mix first. The GPU client can
generate a cacheable full-vocal stem for the retry.
Provision the pinned model pair on the Windows GPU client before deployment.
The local review for 自分勝手Dazzling uses the recovered line timing with the
original soundtrack. See the issue for acceptance checks.

## Dashboard (#62)

Only a future queue retry deadline marks a pending song Deferred. A GPU request or a ready Oracle turn is Queued even when the last attempt was deferred. Keep historical outcomes intact.

## Stem selection (#58)

The default is Mel-Band via the Windows GPU client (#58, #59). Oracle CPU inference was rejected and the benchmark runtime removed. Mel-Band Karaoke requires CUDA on the PC (work/listen). Oracle downloads and queues missing stems via gpu:VIDEO settings. See README for the restricted SSH client and explicit LALAL override. No Windows playlist scheduler. Isolated SSH test took 79 seconds including both transfers for 239 seconds of music. Test directory removed. The KTV GPU shortcut in the user Startup folder runs .venv/Scripts/pythonw.exe gpu_tray.py at sign-in. Check work/gpu-client.log and the forced command for the dedicated ktv-gpu SSH key when troubleshooting.

## Dashboard upload queue (#79)

Queued songs with a saved preparation record display Waiting for upload in green.
The publisher validates the saved render before uploading.

## Start here

- Check `git status -sb` and the current issue. On the maintainer PC from the repo root, run `./work/oracle.ps1` in PowerShell 7 for a read-only summary. This local helper is deliberately ignored. Elsewhere use `./deploy/status.ps1 -Server user@host` with the appropriate identity and pinned host file.
- The summary shows the deployed revision, systemd state, dashboard age, backlog, rolling uploads, remaining API units, catalogue and recorded 24h inference totals. A oneshot service can be activating while processing and inactive between runs. Check its timer first.
- For an accepted change on the maintainer PC, review and stage only intended files and run `./work/oracle.ps1 -Message "Summary (#issue)"`. This wraps deploy/publish.ps1. Verify the exact SHA and next cycle. If the worker lock times out, retry the same clean revision when idle. Never start a competing local worker.

## Production map

- Oracle ARM runs user systemd timers. playlist_worker.py handles comment intake and processing separately. backlog.py owns request state. Only Failed remains a YouTube workflow playlist. Normal requests take priority over catalogue.py. Leave periodic checks to timers. For diagnosis request short filtered logs, never entire journals or credential files.
- batch.py coordinates cached song jobs under work/playlist-jobs. Preserve receipts, pending markers and locks. Check before calling paid services. Keep the 10-minute source limit and rolling 100-upload ceiling per 24h.
- Use the interleaved layout for Japanese with romaji and English. Chinese uses pinyin. Keep backing vocals, fixed-size phrase breaks and artwork. See README for alignment, lyric fallback and preview commands.
- Public uploads are the default. --reupload preserves the original and appends (deprecated) after success. --replace-upload deletes the old copy. Never substitute one on retry. Issue #53 tracks the 42-song layout migration. Check its live state before touching it. Exclusions are Chinese songs and the already updated Go Wild.
- astra_lyrics.py uses a separate ChatGPT login from isolated_debug.py. The worker selects GPT-6.2 Sol for new translations and reuses Astra receipts. The debugger guard measures shared weekly changes around repairs only. No paid API fallback.
- The cloud debugger continues after failed automatic retries and inconclusive proposals within its subscription and rolling run limits. The monitor identifies automatic retries from persisted repair requests. Manual retries are excluded.
- The private dashboard joins failed backlog attempts with retained repair workspaces and automatic retry requests. Repair preparation and verification times come from the saved receipts.
- Issue #56 adds dashboard comment links. Normal intake scans recover host videos for older requests without extra API calls.
- Issue #57 records lyric fallback diagnostics in the worker journal. The monitor replays retained events once for v3 history. While the rolling debugger run limit is full, a second processing error pauses the song until the next slot. Upload receipts remain eligible for confirmation.
- Verified Japanese subtitles remain the final automatic fallback. Topic fallback can recover a unique native title from bilingual LRCLIB listings with matching artist, duration and full subtitle. Vocal verification still applies.

- Issue #61 adds alternate lyric searches for decorated titles and recognizable covers. The vocal fallback tries UtaTen pages in search order and advances after a failed match, even if the title or artist differs. The upload receipt carries the cover lyric credit into the request reply. Set `KTV_SERPAPI_KEY` in the private worker environment to enable Google search results through SerpApi.

## Usage

inference_usage.py reads private work/inference.jsonl. It logs numeric CLI receipts going forward, never lyrics or model responses. Cached translations do not invoke Codex. Missing fields count as incomplete. Crashes before logging can go uncounted. Token counts do not measure subscription percentages. Local desktop usage is separate from this report.
