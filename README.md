# KTV Maker

KTV Maker is a Windows-first toolkit for creating Japanese and Chinese karaoke videos. The current preview takes a backing track, timed lyrics, and an optional background video or photo.

## Render a preview

Use Python 3.10+, Pillow, and FFmpeg on PATH with the `ass`, `libx264`, and AAC components. From PowerShell:

```powershell
python -m pip install Pillow pypinyin
New-Item -ItemType Directory -Force work | Out-Null
ffmpeg -hide_banner -y -f lavfi -i "sine=frequency=220:sample_rate=48000" -t 9 work/demo.wav
python ktv.py --audio work/demo.wav --lyrics examples/preview.lrc
```

The command prints the MP4 path. For a local render, use `--cover path/to/artwork.jpg` to frame the full artwork above the lyric rows on a dark, blurred background derived from the same image. Use `--background path/to/clip.mp4` for a full-screen video or image. With neither option, the standalone renderer uses `work/backgrounds` if it contains media, or a solid background otherwise.

Every render starts with three seconds of silence. Supply `--title "Night Walk" --artist "Demo Ensemble"` or use LRC `[ti:]` and `[ar:]` tags for a local title card. The blurred background remains visible while the credits play. Credits fade out from 1.9 to 2.4 seconds, then album art fades in by the first beat of audio at 3.0 seconds. Keep LRC timestamps relative to the backing track. Rendering shifts the lyric sweeps, guides and end prompt into video time automatically. The [DAM-inspired style](https://youtu.be/7uyEmDL9gKg?t=8) uses two alternating rows, with the next line visible in white, and a red sweep with a white outline at 1080p and 30 fps. The renderer advances lyric and romaji highlights by 250 ms. Furigana and pinyin sweep across their own width over the same interval as their base text. Audio, white lyric cues, alignment and verification retain their original timing. The default typeface is [Zen Old Mincho Black](https://fonts.google.com/specimen/Zen+Old+Mincho) under the [SIL Open Font License](fonts/OFL-ZenOldMincho.txt). Use `--font-file` to select another typeface, such as the bundled Kaisei Tokumin ExtraBold or a font with the appropriate Chinese glyphs. Use `--work-dir` to move the output elsewhere.

The main lyrics keep the same type size and glyph spacing across rows. Overflow wraps into the alternating rows, using balanced widths and favoring word and punctuation breaks. Furigana stays attached to its kanji. Install `SudachiPy` and `sudachidict-core` in the renderer's Python environment to also prefer Japanese phrase boundaries. The alignment environment already includes both packages.

Balanced ASCII or fullwidth parentheses mark backing vocals, including chants that span adjacent cues. The renderer keeps them in the alternating rows in off-white and sweeps only the lead words. Forced alignment uses the lead text and retains backing-only cues for display.

The alignment timing report records unusually stretched or squeezed lead sweeps after alignment repairs. Squeeze detection checks for abrupt compression at a line boundary and considers the line's own pace. For stretched lines the batch compares single and doubled CTC paths on matching local audio frames. Two independently decoded passages must agree with each other and the target. The current detector uses NextFire targets. Other lines retain their flags. Only marginal candidates can trigger a second opinion from a local Faster Whisper Base checkpoint in `work/models/whisper-base`, limited to the candidate audio. Without that checkpoint, uncertain candidates are skipped. The optional probe is limited to 90 seconds and realignment to 240 seconds. Timeout retains baseline timing. Full transcription remains available for missing timing and source retiming. It keeps an inserted repeat only if a second alignment pass resolves the timing and still aligns the following lyric.

Chinese text runs use [Source Han Serif SC Heavy](https://github.com/adobe-fonts/source-han-serif) under the [SIL Open Font License](fonts/OFL-SourceHanSerif.txt). The renderer detects runs before wrapping, using kana, furigana and Chinese character cues to choose a typeface. Bare Han text without kana or furigana is treated as Chinese, since shared Han characters alone cannot identify a language.

Mandarin pinyin appears above each Chinese character with tone marks and follows the lyric sweep. The renderer uses the [pypinyin phrase dictionary](https://pypinyin.readthedocs.io/zh-cn/master/api.html) on each Chinese run before wrapping or applying the sweep. For a name, uncommon phrase, or a reading specific to the recording, use `｜行《py:xíng》` to override one character. The same syntax works inside an enhanced LRC segment and marks the adjoining Han run as Chinese.

The renderer accepts UTF-8 line-timed and enhanced LRC. Enhanced lines use absolute inline timestamps and an explicit terminal timestamp as in [the sample](examples/preview.lrc). Standard LRC gets an approximate uniform sweep from the line start to the next marker, or to the audio end for the final unmarked line. In either format, `｜夜《よる》` adds furigana. The optional tool below prefers song-specific readings from UtaTen and reports dictionary fallbacks.

Reruns reuse a completed render when the audio, background, and generated subtitle track match. Failed encodes leave the final output path unset so the next run can retry.

### Interleaved Japanese layout

The local batch and standalone renderer default to `auto`. The renderer selects interleaving when more lyric cues have kana or Japanese readings than Chinese-only text. English-only lines do not vote. Pass `--layout classic` or `--layout interleaved` to the renderer, or set `layout` for a song in the batch options, to override this choice.

The two groups alternate left and right. Each has a romaji sweep, a smaller static English translation, and the Japanese sweep with furigana. They share the renderer's wrapped rows and segment times. The output directory holds `guide.json` with the timed rows and `comment.txt` with the same words for posting. Romaji uses the available readings, Sudachi tokenization and pykakasi. Its timing inside a word is approximate. Astra (gpt-6.2-astra) receives the full ordered song with repeated rows and reviewed translations for context. Only missing Japanese rows need answers. Install pykakasi, SudachiPy and sudachidict-core locally.

For a cache miss, explicitly choose one mode in the shell that runs KTV Maker. Both send lyrics to OpenAI and use the selected account's allowance. Leave the variable unset for offline-only use, including local replay.

- Set $env:KTV_ASTRA_MODE = "codex" to use the local Codex CLI. Check codex login status and Astra access first. This uses a temporary read-only session.
- Set $env:KTV_ASTRA_MODE = "api" and supply OPENAI_API_KEY through the environment for paid Responses API calls. There is no automatic switch between modes.

Validated responses are stored under work/translations by model, prompt and song content. If a request is interrupted, review usage and the named .pending file before removing it to allow another attempt. Missing or invalid output blocks the render. Set `translations` in each song's options to a JSON object mapping exact wrapped original lines without ruby to English. An empty string suppresses that translation. The standalone equivalent is `--translations FILE.json`. Translation changes affect the render cache key.

To rerender from disk, pass a single song URL for identification and a batch options file keyed by its video ID. This route only reads the supplied final timed lyrics and backing track, plus optional artwork and translations. It skips source downloads, alignment, splitting, uploads and comment posting. It rejects `--channel`. Existing upload receipts are untouched.

~~~json
{"abcdefghijk":{"lyrics":"examples/preview.lrc","backing":"work/demo.wav","layout":"interleaved","translations":{"夜の街を歩く":"I walk through the city at night."}}}
~~~

~~~powershell
.venv/Scripts/python -X utf8 batch.py https://youtu.be/abcdefghijk --local-replay --options work/replay.json
~~~

## Look up songs and prepare Japanese lyrics

```powershell
python lookup.py "https://music.youtube.com/watch?v=o71vyLnNtBo"
python lookup.py "https://music.youtube.com/watch?v=o71vyLnNtBo" --duration 249 --candidate 5492463 --output work/hologram.lrc
python -m venv .venv
.venv/Scripts/python -m pip install pykakasi==2.3.0
.venv/Scripts/python furigana.py work/hologram.lrc work/hologram-ruby.lrc
```

The furigana command searches UtaTen using the LRC title and artist or an opening lyric when metadata is absent. Supply `--title`, `--artist`, or `--utaten-url` when the automatic match needs help. Matching UtaTen readings replace embedded Japanese furigana while preserving the lyric text and timestamps. Use `--no-refresh-ruby` to keep existing readings.

The lookup accepts multiple song links and emits one JSON result per unique video ID. It uses Topic channels and structured YouTube music metadata when available. For unofficial uploads, it recognizes common song and artist title formats and checks them against LRCLIB. A title-only match can supply the artist when the timed results identify a single artist within the recording-duration tolerance.

### Try acoustic alignment

This optional stage uses [lyric-align](https://github.com/LampTales/lyric_align/tree/7475efe99084611cfcfea312cc8b91d2b72e2a67)
with [NextFire's Japanese karaoke checkpoint](https://huggingface.co/NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn/tree/2ab2b5f46539ee284703c281f286b01d2410ee12).
The checkpoint is licensed CC BY-NC-SA 4.0. Place the checkpoint files in `work/models/nextfire`.
Install the optional dependencies inside the project environment:

```powershell
.venv/Scripts/python -m pip install --upgrade pip
.venv/Scripts/python -m pip install torch --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
.venv/Scripts/python -m pip install "transformers>=4.52,<5" "lyric-align @ git+https://github.com/LampTales/lyric_align.git@7475efe99084611cfcfea312cc8b91d2b72e2a67"
.venv/Scripts/python align.py --vocals path/to/lead-vocal.flac --lyrics work/hologram-ruby.lrc --model work/models/nextfire
```

Pass the printed `enhanced.lrc` path to the renderer with the accompaniment and backing-vocal mix as its audio.
The batch supplies the original recording as `--mix` to align.py. The isolated lead remains the primary timing source. Weak lead audio, failed alignment and suspicious short English phrases trigger a second look at the original mix. Short English chants use supported CTC sounds to locate word boundaries and endings. A clearer repetition can supply timing only when the corresponding audio correlates. Other weak lines retry the available Japanese/English or Mandarin aligner. The retry preserves the display text, line anchors and unswept backing responses. Uncertain lines keep the primary result.
The hybrid subdirectory holds the final LRC and report. The report's `hybrid` field marks attempted lines and the primary model diagnostics remain available in the parent folder. Omit `--mix` for a lead-only comparison. To audition vocals locally, pass the original recording as the renderer's `--audio` input. Normal uploads still use the backing track.
Alignment searches through the next LRC marker or the end of the recording. Lines that lack acoustic timings use an approximate sweep across that same interval.
If several highlight steps are compressed against a blank marker, alignment retries that line through the next sung line or the end of the audio. It uses the retry only if the alignment extends past the blank marker and the compressed tail clears.
The adjacent `timing-report.json` identifies lines that retained their baseline sweep and includes the model diagnostics for review.
Matching inputs reuse the saved acoustic alignment.

For songs with Mandarin lines, download the [MMS forced-alignment checkpoint](https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt) and add `--chinese-model work/models/mms-fa/model.pt`. Install `torchaudio` alongside the matching PyTorch distribution. Japanese and English lines use NextFire, while Mandarin lines can include English and use MMS_FA. Lines detected as containing both Japanese and Mandarin retain their baseline sweep and are marked in the report.

## Split a backing track

Mel-Band Roformer Karaoke (aufr33/viperx 10.1956) is the default for new splits. It keeps harmonies in the backing mix and saves the lead for alignment. Inference requires CUDA. The comparison PC already has a usable runtime in work/listen. For a fresh Windows GPU setup with FFmpeg on PATH use the following commands.

~~~powershell
py -3.12 -m venv work/mel-band/env
work/mel-band/env/Scripts/python.exe -m pip install torch==2.8.0 torchvision==0.23.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
work/mel-band/env/Scripts/python.exe -m pip install audioread==3.1.0 audio-separator[gpu]==0.49.1
python mel_band.py --install
python split.py work/sources/o71vyLnNtBo.m4a
~~~

The installer downloads and verifies the checkpoint and YAML. Use the printed backing path with `ktv.py --audio`. Mel-Band caches both FLACs separately from paid jobs. A local failure never submits audio to a paid service.

The Oracle worker uses KTV_GPU_REMOTE=1. It downloads audio and skips the pending song until the PC returns both FLAC files. Only the PC needs weights. Provision a dedicated key ~/.ssh/ktv-gpu whose public key on Oracle is prefixed with `restrict,command="cd /home/ubuntu/ktv-maker && .venv/bin/python gpu_bridge.py serve"`. Verify the Oracle host key in ~/.ssh/ktv-oracle.pending. Run `.venv/Scripts/python.exe gpu_bridge.py ubuntu@HOST` on the PC with FFmpeg on PATH. This client holds an outbound SSH connection and retries after disconnection. Stop with Ctrl+C. Check work/gpu-client.log for errors. Keep playlist scheduling on Oracle.

An exact UtaTen title and artist match or a selected UtaTen page controls lyrics and readings. If the mix and full vocals both fail alignment, flag timing for review. Only unconfirmed search hits may be rejected in favor of recording-verified LRC candidates.

With NextFire enabled and the local work/models/mms-fa/model.pt checkpoint,
Latin-script lyrics first use ordered Whisper word pairs and soft MMS_FA
anchors. At least 65% of both texts and 80% of lines must match, with no
unmatched run over 14 words. Alternating matches check the resulting path
(median at most 200 ms and 90th percentile at most 500 ms). These checks
share a transcript with the guides. Accepted inline LRCs go straight to
rendering. Ineligible or rejected paths continue through the usual checks.

Untimed published lyrics first run through Whisper and eligible whole-song
NextFire refinement on the original mix. When none of the lyric candidates
align, the pipeline retries those same candidates with a full-vocal stem that
includes harmonies. The separation runs on the Windows GPU when remote GPU
mode is enabled. The resulting FLAC is cached by source digest and model
version. The karaoke backing still comes from the selected backing provider.

Before deploying a worker with this fallback, stop the Windows GPU client,
update its code, provision the full-vocal model, and restart it. Put the
Kimberley Jensen Mel-Band Roformer `MelBandRoformer.ckpt` and `config.yaml` in
`work/mel-band/models/full-vocal/`. When using the existing `work/listen`
runtime without `work/mel-band`, use `work/listen/models/full-vocal/`.
The runtime verifies both files against the SHA-256 hashes in `mel_band.py`
before loading them. The bridge still accepts pending backing/lead requests
from the previous revision.

For silent Windows startup install `pystray==0.19.5` in the project .venv. Put a KTV GPU shortcut in the current user's Startup folder targeting the full path to `.venv/Scripts/pythonw.exe` with the quoted absolute path to `gpu_tray.py` and `ubuntu@HOST` as arguments. Set Start in to the project folder. The waveform icon is green when idle, yellow during a song, and red on connection or processing errors. Double-click for the log or right-click to quit after the current exchange. An idle connection can take 90 seconds to close.

For LALAL.AI set `LALAL_LICENSE_KEY` in the environment or Git-ignored `.env.local`. Select a provider in descending priority with `--stem-provider lalal` on split.py or batch.py, `"stem_provider": "lalal"` inside a song's options, or `KTV_STEM_PROVIDER=lalal` in the environment (Oracle uses work/secrets/worker.env). Use `mel-band` to select the local model explicitly. For catalogue migrations using existing paid stems, select `lalal` in the manifest options.

LALAL.AI retains the original lead/backing preset, cache and resumable job IDs. Add `--keep-lead` to split.py for alignment. Use `--retry-failed` after a failed or cancelled paid task.

## Upload to YouTube

Enable [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) in your Google Cloud project. Save the [Desktop app OAuth client JSON](https://developers.google.com/identity/protocols/oauth2/native-app) as `work/secrets/youtube-oauth-client.json`.

```powershell
.venv/Scripts/python -m pip install google-auth-oauthlib filelock
.venv/Scripts/python upload.py auth --channel YOUR_YOUTUBE_CHANNEL_ID
.venv/Scripts/python upload.py upload path/to/karaoke.mp4 --channel YOUR_YOUTUBE_CHANNEL_ID --title "Song title | Karaoke"
```

The authorization command opens Google consent in your browser and verifies the resulting channel ID. New uploads are public by default. Use `--privacy private` or `--privacy unlisted` to override that default. OAuth tokens and resumable upload records stay under the Git-ignored `work/secrets` directory.

Run the same command to resume an interrupted transfer or retrieve the recorded video link. If an upload session has expired, check YouTube Studio for an existing upload before starting another. Run `auth --renew` to request new Google consent.

To change an existing video's visibility in place, authorize management with `auth --renew --manage`, then run `upload.py visibility VIDEO_ID --channel YOUR_YOUTUBE_CHANNEL_ID --privacy public`.

### Local experiment with lyric comments

New public and unlisted batch uploads and replacements save a comment draft and post it after the upload receipt is saved. The playlist worker waits for processing and accounts for the insert. Existing receipts without a draft, private uploads and standalone MP4 uploads are skipped. The comment requires management consent (`upload.py auth --channel YOUR_YOUTUBE_CHANNEL_ID --renew --manage`).

The interleaved renderer supplies its own comment. In classic mode, provide a reviewed UTF-8 file through the song's `lyric_comment` option or let the batch derive the comment from the final LRC and available translations. Drafts outside 1–10,000 characters are skipped. Review the draft before opting into uploads when using custom text.

The comment receipt lives in `work/playlist-jobs/lyric-comments/CHANNEL-VIDEO.json`. Rerun the batch for that song and channel to resume from a saved upload. A lost insert response triggers a lookup for a matching channel comment. If the result remains uncertain, inspect the video before clearing the sending receipt. Test locally with `.venv/Scripts/python -m unittest discover -s tests -p test_lyric_comment.py`.

## Run a song or playlist from PowerShell

From the project folder, use Python 3.10+ and put FFmpeg and FFprobe on PATH. Set up the stem provider as described above. Set up YouTube OAuth if you want to upload.

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install Pillow yt-dlp ytmusicapi filelock pypinyin pykakasi==2.3.0 google-auth-oauthlib rapidocr-onnxruntime
.venv/Scripts/python -X utf8 batch.py "https://music.youtube.com/watch?v=VIDEO_ID"
.venv/Scripts/python batch.py "https://music.youtube.com/playlist?list=PLAYLIST_ID" --channel YOUR_YOUTUBE_CHANNEL_ID --nextfire work/models/nextfire --chinese-model work/models/mms-fa/model.pt
```

Omit `--channel` to render locally. Batch lyric verification needs a local Whisper model or eligible subtitles. The standalone renderer still accepts reviewed LRC timing. The batch emits a JSON result for each unique track and continues past tracks that need input or fail. The command exits with a nonzero status if any track remains blocked. Use `--retry-failed-splits` to retry a split that the provider marked failed.

The batch looks up release artwork using the source track, artist, and album when available. If it cannot match a release, it uses the source video's thumbnail, then a solid background if no image is available. Artwork is cached per song. Use `--options work/playlist-options.json` to supply a local `cover` image or a full-screen `background` file. The same options file accepts credits, an LRC path, a specific LRCLIB candidate ID, or an UtaTen URL.

```json
{
  "abcdefghijk": {"title": "Song title", "artist": "Artist", "lyrics": "work/song.lrc"}
}
```

Once an upload succeeds, the batch stores its link per source video ID and destination channel in `work/playlist-jobs`. Rerunning the same playlist retries blocked tracks and returns completed upload links without sending the files again.

### Recording verification

The batch tries UtaTen first, including localized titles and cover aliases. Set `utaten_url` to pin a page. Each page keeps its own text and readings. Faster Whisper checks them against the original mix, then the worker retries rejected pages on full vocals before considering LRC text. A matching page supplies both lyrics and pronunciation. The worker never searches for a second page to overwrite those readings.

Fresh LRCLIB results, pinned candidates, supplied files and legacy `source.lrc` files are candidates. The worker strips embedded readings and regenerates timestamps against the recording, including for enhanced LRC. It rechecks the text on each run and can reuse a transcript keyed to audio, model and language. For incomplete Japanese matches, NextFire can estimate whole-song timing and cross-check it against Whisper.

The resulting `transcription-draft.lrc` retains published ruby. Where a unique surrounding phrase identifies literal kana in the transcript, those kana can supply missing readings. Whisper often emits kanji, so some pronunciations still need dictionary fallback. The worker rebuilds `verified-readings.lrc` for Japanese drafts and keeps numeric compounds together. Setting `refresh_ruby` to false cannot make source LRC readings authoritative.

When the usual references miss, the worker also searches titles with presentation tags such as `[Original MV]` removed. For recognizable covers, it can search by song title without the cover artist. It uses alternate recordings for lyric text and estimates timing against the submitted recording. When that succeeds, the completion reply names the artist credited by the lyric source.

Set `KTV_SERPAPI_KEY` in the worker's private `work/secrets/worker.env` to use Google's organic results for UtaTen discovery. The query uses `utaten` and the title and artist when known. The worker accepts only UtaTen lyric pages and still checks their titles and credits. Yahoo! Japan is used when the key is absent or SerpApi is unavailable.

Install the optional local dependency with `python -m pip install faster-whisper`. The batch discovers local Hugging Face model snapshots under `work/models/whisper`. Use `--whisper-model` on the CLI or `whisper_model` in the worker config to point to a specific local Faster Whisper model directory. An explicit `lyrics` override replaces LRCLIB candidates and accepts timed LRC or plain lyrics.

If Whisper cannot supply usable timing, automatic lookup checks human-provided Japanese subtitles. It verifies sung cues against UtaTen and retains source timestamps in `subtitle-draft.lrc`. For live performances with alternate lyrics, set `subtitle_ranges` to reviewed pairs of start and end times in source seconds. If every automatic source is exhausted, the worker reports that usable lyrics are needed.

### Replace an upload after editing a render

Use a song URL to replace one track, or a playlist URL to check every track in it. Give the batch the same lyric and model options you want for the new render. Cached stem splits are reused.

```powershell
.venv/Scripts/python upload.py auth --channel YOUR_YOUTUBE_CHANNEL_ID --renew --manage
.venv/Scripts/python batch.py "https://music.youtube.com/watch?v=VIDEO_ID" --channel YOUR_YOUTUBE_CHANNEL_ID --options work/playlist-options.json --replace-upload
```

Use `--reupload` in place of `--replace-upload` to keep the previous upload, its URL, comments and visibility. Once the new video is processed at the requested visibility, the batch appends ` (deprecated)` to the old title once. It saves the old receipt as `previous-CHANNEL-VIDEO.json`. Resume interruptions with the same flag. Unchanged renders are skipped.

The Oracle worker can run one preserved reupload per idle processing cycle from `work/playlist-jobs/reupload-CHANNEL.json`. The manifest has an explicit `active` boolean and a `songs` object keyed by source video ID. Each entry needs the exact public `previous` URL and an `options` object. The migration forces interleaved layout and requires cached stems. Check the manifest for completion URLs or blocked entries. Set active to false between cycles to pause. No manifest means no catalogue processing.

With `--replace-upload`, the batch compares the rendered MP4 with the previous upload receipt. When it changes, the batch uploads the replacement, verifies processing and visibility, and deletes the previous video recorded for that song and channel. Without the flag, a completed song returns its saved link even after renderer or input changes. Resume an interrupted replacement with the same command.

Run replacements on the worker host so the command can update the channel backlog and queue edits to existing request replies. On its next intake cycle the worker replaces the retired URL in matching single-song and playlist replies. It skips missing, ambiguous or manually edited replies. The channel's lyric comment on the new upload is handled separately. Both song boards show recorded events in the viewer's local time. Queue timestamps are available for tracks added after timestamp tracking began.

## Comment worker and internal backlog

Run the scheduler on exactly one machine. The Linux ktv-intake timer handles scanning, imports, acknowledgments and replies every two minutes independently of the ktv-worker processing timer. Use `journalctl --user -u ktv-intake.service` to see polling. The services share the same SQLite state and quota meter with separate locks. The CLI defaults to both phases for a standalone run. Avoid manual combined runs alongside active timers. The worker polls published comments and replies
on the channel, skips its own posts and records each distinct source link per comment.
A watch URL with a list parameter requests just the video. An explicit YouTube or YouTube
Music playlist URL requests its accessible songs. Generated RD and UL mixes are ignored.
User playlists are read as sources only. Failed is the only managed YouTube playlist.
Old workflow IDs in previous configs are only used to reject self-referential submissions.

The SQLite file at `work/playlist-jobs/backlog-CHANNEL.sqlite3` holds the comment cursor,
requests, playlist snapshots, results, sweep flags, feedback outbox and quota estimates.
Back it up with the upload receipts. On first run the worker resumes from the old comment
checkpoint. Drain legacy queues before switching since their contents are not polled.
A scan uses a two-minute overlap with unique submission keys. Each poll admits up to
50 ordinary links and ten 50-item playlist pages. Unfinished imports resume on the
next poll. A completed snapshot is stable even if its source changes later.

Playlist requests get an acknowledgment with the unique song count and grouped results
every 25 outcomes and at completion. Single songs receive individual results. One like
is scheduled per accepted comment. Replies target the enclosing top-level thread.
The worker rotates among requesting authors and processes up to three tracks per run.
Oversize songs are recorded as too_long and skipped. Temporary errors stop processing
for that run and defer the affected track for five minutes. The worker never enables
replacement uploads. Confirmed recordings reuse existing receipts.

The three oldest outstanding single-link songs per author take priority at each
track boundary. Deferred songs still hold a place. Later singles share bulk service
with playlists and multi-link comments until promoted. Authors and requests rotate
within a class. Ready viewer work precedes idle catalogue maintenance.

The worker targets 80 uploads per rolling day at the normal 100-upload ceiling.
Each upload (including CLI) advances the next background slot 18 minutes from
the later of its timestamp and the previous schedule. Singles can run ahead,
so a burst of 10 uses the next 10 slots. Idle periods bank at most one turn.
The schedule replays per-channel upload receipts including uncertain final PUTs.
Cached completions cost no additional slot. The private dashboard shows the
balance, effective ceiling, viewer headroom, next expiry and limiting resource.
The next slot is an estimate before processing time and future requests.

The worker budgets 8,500 general units daily, reserving 1,600 for polling and
another 2,000 from background work for viewers. Reads cost one unit and comment
writes and playlist edits cost 50. A separate project counter in
`work/secrets/youtube-uploads/insert-count.json` charges before each resumable
upload POST, even on failure. Resuming an existing session costs no new POST.
Both API budgets reset at Pacific midnight. Other clients and activity before
counter installation are outside the estimates. Background work leaves 20
upload calls for viewers at the normal ceiling.

On uploadLimitExceeded the worker waits for the oldest rolling receipt to
expire plus a minute, with a minimum five-minute backoff doubling to six hours.
Repeated rejections with recent uploads lower the worker ceiling to the observed
count. The target scales to 80% and the ceiling can rise by five per elapsed
day through the latest successful upload, up to 100. Channel limits are estimates.
Project quota errors pause further API work until reset. On Windows install `tzdata` in the venv.

Authorize the KTV channel with `upload.py auth --channel CHANNEL_ID --renew --manage`.
Save the worker configuration under work.

```json
{
  "channel": "YOUR_YOUTUBE_CHANNEL_ID",
  "failed": "FAILED_PLAYLIST_ID",
  "daily_units": 8500,
  "poll_reserve": 1600,
  "options": "work/playlist-worker-options.json",
  "nextfire": "work/models/nextfire",
  "chinese_model": "work/models/mms-fa/model.pt"
}
```

From the project folder, run one cycle with `.venv/Scripts/python -X utf8 -u playlist_worker.py --config work/playlist-worker.json`. For a scheduled Windows run without a visible console, use `.venv/Scripts/pythonw.exe quiet_worker.py --config work/playlist-worker.json --log work/playlist-worker.log` with the project folder as its working directory. Set the task to skip overlapping runs. The worker also holds a local lock.

### Linux worker deployment

For authenticated intake, set `KTV_YOUTUBE_COOKIES` to an absolute path in
`work/secrets/worker.env` using `KTV_YOUTUBE_COOKIES=/path/to/session.txt`.
Use a private, writable Netscape file limited to YouTube for the download account.
Keep both files at mode 600. Without the setting, downloads remain anonymous.
Replace an expired session between runs. YouTube channel management uses separate OAuth credentials.
On ARM64 use CPU wheels for torch and torchaudio. The tested Faster Whisper 1.2.1
environment uses PyAV 17.1.0 because PyAV 19 rejects its metadata_errors argument.

Use a persistent Linux VM with Python, FFmpeg with libass, and disk for models, cached audio and receipts. Place the checkout at `~/ktv-maker`, create a native Linux `.venv`, and install the dependencies and models documented above. Test the model packages on the VM's architecture before cutover.

Transfer the configuration, song overrides, OAuth and optional LALAL.AI credentials, upload receipts, and playlist job state privately. Keep credentials readable only by the worker account. Preserve the Windows worker until the Linux runtime is ready, then stop the Windows task before copying the final state and starting the Linux worker. Run one cycle with `.venv/bin/python -X utf8 -u playlist_worker.py --config work/playlist-worker.json`.

Two Oracle preparation processes each handle one song per turn, with automatic preparation paused at 60% usage of the filesystem holding work/. This includes failed and deferred jobs, system files and models. In-flight tasks can cross the threshold. Viewer requests and publishing continue under the existing safety and quota rules. The PC can separate a recording while Oracle checks lyrics. A dedicated Oracle publisher checks for a verified render every 15 seconds after its previous turn, rechecking priority, pacing and quotas. Separate service locks and transactional track claims protect retries. Keep both preparation timers and the publisher enabled.

Install the provided user units and enable lingering for the worker account to run without SSH sessions.

```sh
mkdir -p ~/.config/systemd/user
install -m 644 deploy/ktv-*.service deploy/ktv-*.timer ~/.config/systemd/user/
sudo loginctl enable-linger "$(id -un)"
systemctl --user daemon-reload
systemctl --user enable --now ktv-worker.timer ktv-secondary.timer ktv-publish.timer ktv-intake.timer ktv-health.timer
journalctl --user -u ktv-worker.service
```

Use these commands from the deployed checkout. Status does not call YouTube.
After fixing a failed song, enqueue it once with its source ID. A confirmed success
removes the corresponding entry from Failed. An unsuccessful retry stays in Failed.

```sh
.venv/bin/python playlist_worker.py --config work/playlist-worker.json --status
.venv/bin/python playlist_worker.py --config work/playlist-worker.json --retry-failed VIDEO_ID
```

## Pipeline design

| Stage | Planned behavior |
| --- | --- |
| Intake | Accept a YouTube or YouTube Music song or playlist link. Normalize songs to video IDs, expand playlists with yt-dlp, and cache audio by source video ID. Keep the source link and version metadata. Allow a local audio attachment for the identified recording. |
| Stems | Run Mel-Band Karaoke locally by default. Only on explicit selection submit audio to [LALAL.AI](https://www.lalal.ai/api/v1/docs/), persist its file and task IDs, and resume polling or downloading after a restart. Cache completed backing tracks by audio digest and separation settings. Surface ambiguous submissions for review before resubmitting. Allow local backing tracks to enter at this stage. |
| Lyrics | Search a provider with suitable reuse terms, then verify the version and timing granularity. Offer LRC attachment and a timing correction step when lyrics are missing, line-timed, or mismatched. Keep the selected rendition and normalized cues with the job. |
| Render | Use [FFmpeg and libass](https://ffmpeg.org/ffmpeg-filters.html#ass) to generate a short preview before full export. Use the reference clip to define layout, lyric lead-in, sweep, typography, and whether furigana or pinyin is needed. Evaluate a custom compositor or Resolve integration if the agreed style needs effects the ASS renderer cannot express. |
| Upload | Opt in to [YouTube OAuth uploads](https://developers.google.com/youtube/v3/guides/auth/installed-apps) by supplying a channel. New uploads default to public. The batch saves the resumable upload session and completed video ID for retries. |

The local batch uses a file lock per song and saves receipts by destination channel. A shared worker deployment can move stage status and artifact references into SQLite, with one claim per job and stage. Keep large media in a configurable workspace directory. Source identity catches repeat links, input fingerprints catch duplicate files and invalidate downstream results when inputs change, and stage state distinguishes missing inputs, running jobs, retryable failures, and completed work. Different recordings of a song remain independently addressable.

## Milestones

1. Match a short reference clip and render one real song from local inputs.
2. Add the job store, link and playlist intake, and resumable stem separation.
3. Add lyric lookup and a review path for wrong or incomplete timings.
4. Add optional YouTube OAuth upload and verify recovery from an interrupted upload.

## Publish an accepted build

On Windows use PowerShell 7.4+ and stage only reviewed files. Run
`./deploy/publish.ps1 -Message "Describe the change" -Server ubuntu@YOUR_VM`.
Supply the SSH key and pinned host file via -Identity and -KnownHosts if needed.
The release runs checks, publishes to main and invokes `bash deploy/release.sh COMMIT_SHA`
in the existing VM checkout. Rerun with a clean tree to retry an interrupted release.
The VM checks the staged revision before fast-forwarding under the worker lock.
Check the next run with `journalctl --user -u ktv-worker.service -n 15`.
For rollback, revert the offending commit locally and publish the reviewed revert.

For a fresh Ubuntu 24.04 ARM64 host, clone main at ~/ktv-maker. Install python3-venv,
git, ffmpeg, fonts-noto-cjk, libgl1 and libglib2.0-0t64. Create the venv there.
Install the tested ARM dependencies with
`.venv/bin/pip install --extra-index-url https://download.pytorch.org/whl/cpu -r deploy/requirements-arm64.txt`.
Restore private state and models as described above before enabling the timer.

## Storage housekeeping

The primary worker releases karaoke renders, OCR sources, original M4A audio,
all matching stems (including paid splits) and their alignment audio one hour
after confirmed YouTube processing. It checks the current receipt, skips pending
jobs and replacements, and retains shared stems until the last source is eligible.
Older confirmations use the original file's timestamp and content hash. Keep
receipts, lyrics, models, failure history and split metadata. Below 4 GiB free,
new work pauses. Reacquire audio for debugging.

The PC stem tray uses temporary files for each exchange. Every ten minutes it
checks interrupted transfers through the pinned SSH connection. Oracle must
match the video ID and source hash to an eligible confirmation before release.
Whisper and NextFire process samples in memory. No Windows scheduler is needed.
Run `python housekeeping.py` for a dry run or add `--apply` for the same cleanup.

## Health monitoring

The independent ktv-health.timer samples the worker journal and local session
readiness every five minutes. Inspect work/health.json or run
`journalctl --user -u ktv-health.service`. It records up to 48 state changes
without copying provider messages. Each check also reads Failed, charging one unit per page to the worker budget. A session
can look valid locally and still be revoked remotely. Actual provider errors
are detected from worker runs. The monitor tolerates a two-hour active job
and flags ten minutes without a completed idle run.

The Windows incident relay reads only this status over a dedicated SSH key
restricted on the VM to `restrict,command="/usr/bin/cat /home/ubuntu/ktv-maker/work/health.json"`
in authorized_keys. Use `python check_cloud.py ubuntu@YOUR_VM` to inspect it.
Oracle keeps 256 recent transitions in the snapshot. A failed playlist read preserves
the previous entries and records an outage. The health poll and Windows check each
run every five minutes. Allow about ten minutes for delivery while signed in.

Install with PowerShell using
`./deploy/install-events.ps1 -Server ubuntu@YOUR_VM -Thread YOUR_DEBUGGER_THREAD_UUID`.
The KTV Maker Incident Relay task uses pythonw and the existing read-only SSH key.
It invokes the logged-in Codex desktop CLI only for new incidents, removals,
recoveries or two consecutive unavailable snapshots. The debugger reconciles existing failures once and investigates new ones.
A separate clone under work/repair-* holds each proposal and regression tests.
The supervisor limits changed paths, runs tests, pushes main without force and invokes
deploy/repair.sh via a separate restricted SSH key named ktv-repair. Configure its
authorized_keys entry with restrict,command="/bin/bash /home/ubuntu/ktv-maker/deploy/repair.sh".
Oracle verifies main, tests and releases the exact commit, then rechecks the failed
attempt IDs under lock before adding covered songs to the internal queue.
Unchanged Failed entries do not trigger repeated repairs. Interrupted repairs get up to
three attempts. If the desktop owns the debugger chat, the CLI uses an ephemeral
repair session and leaves the report in work/codex-delivery-*.report until the
debugger can resume. Keep the signed-in machine available for delivery. The interactive Windows session must be
online to receive events. The Linux timers run independently. Keep the hourly
heartbeat paused and the local media worker disabled.

Inspect `work/codex-events.log`, `work/codex-events.json` and each local
`work/codex-delivery-*.txt` receipt. Failed deliveries back off 15 minutes.
The CLI resumes the configured session. It does not create a scheduled Inbox task.
Disable with `Disable-ScheduledTask -TaskName 'KTV Maker Incident Relay'`.

## Private dashboard

Oracle runs ktv-monitor.service on loopback. Use deploy/dashboard.ps1 -Server ubuntu@YOUR_VM
to forward it to http://127.0.0.1:8765 with the dedicated ktv-dashboard SSH key.
Restrict that key to the loopback port with permitopen and deny shell commands.
The monitor reads the backlog in read-only mode, polls local receipts and stores stage
boundaries from the worker journal. Historical runs use the available log markers.
Run time ends at upload handoff or failure and excludes queue and confirmation waits.
The Failed playlist count includes pending retries until YouTube confirms success.
Expand a song under Song history to see its failed attempts, saved debugger
outcomes and links to verified repair commits. Automatic retries show the next
attempt number. Older attempts may be missing timestamps or repair outcomes.

Select **Automated debugging** in Song history to find songs included in an
Oracle Codex call, including songs that later completed. Expand a song and open
**Conversation** under its failed attempt. Songs in a batch share a transcript.
The call count measures inclusion in investigations. Check the final RETRY line,
verified release and subsequent attempt to see which songs were actually retried.
A historical reply can only show the saved proposal. A pending call shows its
prompt until the runner returns. Reopen the conversation to see the latest data.

## Debugger ownership and usage

The active debugger samples the account-wide Codex weekly meter around its
own model runs. It stops starting turns after 30 measured percentage points, or
if the meter cannot be read. Concurrent usage, rounding and delayed updates
affect attribution. This cannot interrupt an active run. Monitoring begins at
installation. The private dashboard shows the numeric snapshot. Translation calls share the account but are outside this debugger guard.

Oracle's ktv-debug.timer starts a supervisor without model calls by default.
Install the Codex CLI and sign in with the same ChatGPT subscription separately
as the worker and as ktv-debug. Keep their homes and credentials separate.
Install the matching codex-code-mode-host beside codex. On Oracle Ubuntu,
the debugger uses a root-owned, ktv-debug group-only copy of /usr/bin/bwrap
at /opt/ktv-debug/bin/bwrap with the ktv-debug-bwrap AppArmor profile granting
user namespaces to that binary only. Refresh the copy after bubblewrap updates.
Keep system-wide user namespace restrictions enabled. Test a disposable edit
after CLI or sandbox updates. Run cloud_debug.py --check to verify the source handoff. Check the isolated
login and weekly meter before switching over. The supervisor uses a repo-scoped
SSH publishing key. Set work/secrets/cloud-debug.json to
`{"auth":"chatgpt","weekly_runs":30}` and disable the Windows incident relay
at cutover. The rolling run count is an additional guard independent of the
30 percentage point estimate. API billing configurations are rejected.
Remove the file before returning to Windows. Keep the local media worker disabled.
The cloud supervisor continues investigating failed automatic retries and opens
a fresh investigation after an inconclusive proposal. The subscription usage
and rolling run limits pause new investigations until budget is available.
Manual retries are excluded.
Monitor ktv-debug.service
and the private operations repository. The latter uses its own SSH key, changed
incident snapshots and a GitHub Actions workflow for issue updates.

## Public song requests

https://dashuaige92.github.io/ktv-maker-status/ shows the public song list.
Oracle checks for changes every ten minutes using ktv-public.timer. A dedicated
deploy key can write only to the separate public site repository. The publisher
builds a new object from allowed fields in public_status.py. Never publish
work/dashboard.json, the private dashboard HTML or the operations repository.

### Manage queue

Use Manage queue on the private SSH-forwarded dashboard to cancel a waiting
song, the waiting portion of one playlist submission, or a pending import.
The operation records cancellations in SQLite. It cannot remove published
videos, interrupt a claimed conversion or cancel a pending upload confirmation.
Cancellation does not ban future submissions. The trusted boundary is access
to the local SSH tunnel. Same-origin POSTs require the dashboard token.
Keep port 8765 on loopback. Anyone with access to that tunnel can manage requests.

### Oracle translation identity

The playlist worker service selects Codex for Astra and removes API key variables. Before deploying, install Codex on the worker PATH and sign in as the worker user with the same ChatGPT account used by the Windows incident relay. Verify with `codex login status`. The check confirms the login method only. Windows sessions do not follow the deployment. Keep the isolated cloud debugger account separate. Cached and reviewed translations remain available without a login.

## Discovery preview

Run from the PC project root. The PC owns work/discovery.sqlite3. Start each
curator run in a fresh context with one brief, optionally supplying up to two
artist, title or exact video ID lookups. Choose a category with a shortage.
Keep raw API responses, song history, previous conversations, snapshots and
sync logs out of model input. Never import either sample list.

```powershell
python discovery.py brief
python discovery.py brief "Roselia" "MyGO!!!!!"
python discovery.py import work/candidates.json
python discovery.py sync ubuntu@HOST --identity PATH_TO_BATCH_SSH_KEY
```

Brief alternatives above return target, eligible and missing counts. Each
lookup returns at most ten matches. Each component fits 3,000 UTF-8 bytes
and the entire brief fits 9,000 bytes. These are byte limits on catalogue
context, not token limits on research. One brief per session is a curator
instruction. The CLI caps queries per invocation.

Import takes a UTF-8 JSON array. Each object needs artist, title, category,
an integer score from 0 through 100 and url (a resolved YouTube song link).
The caller checks recording and availability. Import validates URL syntax,
normalizes artist/title identity and keeps the first source for each identity.
Reimport the same identity and video ID to update score and category.
Include version distinctions in the title. No automatic source resolution yet.

Targets are anime_new 225, anime_classic 270, pop_new 150, pop_classic 75,
anime_deep 270, franchise 270, vtuber 150 and vocaloid 90. Sort each category by score
and interleave proportionally. Leave unfilled quotas open.

Sync requires both installations on this revision and a batch-capable SSH
identity with the pinned host in ~/.ssh/ktv-oracle.pending (override with
--hosts). Oracle history and receive actions are internal SSH endpoints.
The PC remembers all observed request and job receipt source IDs, including
failed attempts, across syncs. The single-channel preview is replaced
atomically on Oracle only for newer revisions. Keep the PC clock synchronized.
The private monitor shows category counts and ten upcoming songs. On Oracle, touch work/automatic.enabled to enable public automatic uploads.
Remove the marker to stop new admissions. Already admitted songs finish normally.
Only process mode admits unseen songs in rank order, up to two outstanding
when no viewer requests are collecting or pending. Playlists precede automatic
songs. During upload pacing the worker can prepare up to two background renders.
Other capacity holds still apply. The worker saves prepared metadata in SQLite,
checks the video digest on resume and rechecks priority and capacity before
publishing. An upload receipt takes precedence over a prepared render.
A running conversion can still delay the next upload on this single worker.

Run python -m unittest discover -s tests -p test_discovery.py for synthetic
catalogue, restart, interrupted transfer and mocked SSH checks.

## PC discovery and curation (#68)

Use the same PC working directory as discovery.py. Read one brief and
choose fresh leads for categories with shortages. Use current release or
chart evidence for trending picks, long-term familiarity for classics,
and specific fan demand for deeper cuts, franchises and VTubers. For vocaloid, favor popular original Vocaloid recordings across producers and eras. Verify the vocal version for producers who also release human vocals. Never
copy the sample lists. The curator assigns categories and scores. Use
an exact title for anime tie-ins or artists spanning multiple categories.
Omit title only when the artist's catalogue fits the category.

Write a private UTF-8 JSON array of 1–20 objects in work/leads.json.
Each object needs artist, category and integer score (0–100). Optional
title must match after Unicode, case and whitespace normalization.
Run python curator.py work/leads.json --budget 60. This contacts YouTube
Music via ytmusicapi without upload credentials. Budget counts search
and get_song calls (1–100), not internal HTTP retries or upload quota.
Each lead examines up to 20 song results and accepts up to three.
Rotate leads if the budget runs out. Only aggregate counts and remaining
shortages go to stdout. Use discovery.py sync separately.

Require playable official audio or music video metadata, matching ID,
title and artist, and 100–600 seconds. Skip common alternate versions, shortened edits and duplicate official
video titles with matching artist and recognizable video labels.
Strict matching may miss collaborations or localized names. Category
relevance comes from the lead. This does not verify reuse rights.
Each accepted recording commits alongside its evidence. Retry after a
network error to skip saved IDs and expand further. Pass --refresh with
exact titles to rescore existing matches. Missing results do not delete
old entries. Scores use 80% curator judgment plus 2.5 points per order
of magnitude of source views, capped at 20 points. Channel performance
feedback is deferred. Snapshot quotas still apply to the larger pool.

Run python -m unittest discover -s tests -p test_curator.py offline.

## Optional PC inference

Oracle preparers set `KTV_INFERENCE_REMOTE=1`. The existing restricted SSH key can open an `inference-v1` session. It serves the private Oracle work/inference.sock, sending 16 kHz mono float samples for Whisper Medium, Whisper Base or NextFire. Oracle validates request hashes, timestamps and emission dimensions before using replies. CPU inference handles outages, custom Medium snapshots and unsupported configurations. UtaTen readings, transcript checks, forced alignment and publication stay on Oracle. The two preparers share one inference client. GPU numerical results can differ from CPU results.

Use a Windows Python 3.11 CUDA PyTorch 2.8 environment with filelock. Install transformers==4.57.6, faster-whisper==1.2.1, ctranslate2==4.9.2 and numpy==2.3.5 into work/infer-deps using pip --target. Mirror Oracle's NextFire and Systran Medium snapshot directories under the models root and its Whisper Base files into work/whisper-base. Run `python gpu_inference.py test MODELS_ROOT` for synthetic CUDA checks, then `pythonw gpu_inference.py USER@HOST MODELS_ROOT` at login with the existing pinned host and ktv-gpu key. No Windows scheduler is needed. Disable the shortcut and exit the client to return to CPU inference.
