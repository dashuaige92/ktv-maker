# KTV Maker

KTV Maker is a Windows-first toolkit for creating Japanese and Chinese karaoke videos. The current preview takes instrumental audio, timed lyrics, and an optional background video or photo.

## Render a preview

Use Python 3.10+ and FFmpeg on PATH with the `ass`, `libx264`, and AAC components. From PowerShell:

```powershell
New-Item -ItemType Directory -Force work | Out-Null
ffmpeg -hide_banner -y -f lavfi -i "sine=frequency=220:sample_rate=48000" -t 9 work/demo.wav
python ktv.py --audio work/demo.wav --lyrics examples/preview.lrc
```

The command prints the MP4 path. Add `--background path/to/clip.mp4` to override the default background. Photos and videos in `work/backgrounds` form the default library. The renderer picks one deterministically from the audio fingerprint, crops it to fit, and loops video as needed. With an empty library, it uses a solid background. See [background sources](backgrounds.md) for starter assets.

The backing track supplies the soundtrack and sets the duration. Use `--font` to select an installed font family and `--work-dir` to move the output elsewhere. The first [DAM-inspired style](https://youtu.be/7uyEmDL9gKg?t=8) uses wide lettering, furigana above kanji, and a red sweep at 1080p and 30 fps. The selected font and outline treatment are provisional.

The renderer accepts UTF-8 line-timed and enhanced LRC. Enhanced lines use absolute inline timestamps and an explicit terminal timestamp as in [the sample](examples/preview.lrc). Standard LRC gets an approximate uniform sweep from the line start to the next marker, capped at six seconds. In either format, `｜夜《よる》` adds furigana. Dictionary readings can be generated with the optional tool below. Review readings against the actual vocal, particularly for alternate or stylized pronunciations.

Reruns reuse a completed render when the audio, background, and generated subtitle track match. Failed encodes leave the final output path unset so the next run can retry.

## Look up songs and prepare Japanese lyrics

```powershell
python lookup.py "https://music.youtube.com/watch?v=o71vyLnNtBo"
python lookup.py "https://music.youtube.com/watch?v=o71vyLnNtBo" --duration 249 --candidate 5492463 --output work/hologram.lrc
python -m venv .venv
.venv/Scripts/python -m pip install pykakasi==2.3.0
.venv/Scripts/python furigana.py work/hologram.lrc work/hologram-ruby.lrc
```

The lookup accepts multiple song links and emits one JSON result per unique video ID. An unavailable song or lyric provider produces a per-song result and the next song is still processed. Topic channels supply the artist for this prototype. Other channels are marked for review. The lyric lookup reports candidate recording lengths and albums for selection. Playlist expansion is a later stage.

## Pipeline design

| Stage | Planned behavior |
| --- | --- |
| Intake | Accept a YouTube or YouTube Music song or playlist link. Normalize songs to video IDs, expand playlists through the [YouTube Data API](https://developers.google.com/youtube/v3/docs/playlistItems/list), and keep the source link and version metadata. Begin with a local audio attachment or an authorized file source for the identified recording. |
| Stems | Submit audio to [LALAL.AI](https://www.lalal.ai/api/v1/docs/), persist its file and task IDs when available, and resume polling or downloading after a restart. Cache completed instrumentals by audio digest and separation settings. Surface ambiguous submissions for review before resubmitting. Allow local instrumentals to enter at this stage. |
| Lyrics | Search a provider with suitable reuse terms, then verify the version and timing granularity. Offer LRC attachment and a timing correction step when lyrics are missing, line-timed, or mismatched. Keep the selected rendition and normalized cues with the job. |
| Render | Use [FFmpeg and libass](https://ffmpeg.org/ffmpeg-filters.html#ass) to generate a short preview before full export. Use the reference clip to define layout, lyric lead-in, sweep, typography, and whether furigana or pinyin is needed. Evaluate a custom compositor or Resolve integration if the agreed style needs effects the ASS renderer cannot express. |
| Upload | Add an opt-in [YouTube OAuth upload](https://developers.google.com/youtube/v3/guides/auth/installed-apps) with a private default. Persist the resumable upload session and resulting video ID for retries. Confirm channel, visibility, and metadata before the first upload. |

Use SQLite once jobs span multiple stages. Keep status and artifact references per stage, with one claim per job and stage. Keep large media in a configurable workspace directory. Source identity catches repeat links, input fingerprints catch duplicate files and invalidate downstream results when inputs change, and stage state distinguishes missing inputs, running jobs, retryable failures, and completed work. Different recordings of a song remain independently addressable.

## Milestones

1. Match a short reference clip and render one real song from local inputs.
2. Add the job store, link and playlist intake, and resumable stem separation.
3. Add lyric lookup and a review path for wrong or incomplete timings.
4. Add optional YouTube OAuth upload and verify recovery from an interrupted upload.
