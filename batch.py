"""Run the KTV stages for a YouTube song or playlist."""

import argparse
import copy
import hashlib
from itertools import chain
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError

from filelock import FileLock

import furigana
import lyric_comment
import os
import split
from artwork import source_cover
from ktv import INLINE, KANA, RUBY, audio_duration, file_digest, parse_lrc
from lookup import caption_lyric_candidates, display_credits, music_video_credits, credit_key, get_json, lookup_song, lyric_candidates, youtube_id, yt_dlp_args, video_credit_candidates, video_lyric_titles
from lyric_timing import plain_lines, transcribe_lines
from subtitle_lyrics import caption_lrc
from upload import DEFAULT_VISIBILITY, VISIBILITIES, save_json
from utaten import ConfirmedLyrics, normalized, romanized_title_matches, vocal_lyric_pages


ROOT = Path(__file__).resolve().parent
SOURCES = ROOT / "work" / "sources"
JOBS = ROOT / "work" / "playlist-jobs"
YOUTUBE = "https://www.youtube.com/watch?v="
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
MAX_TRACK_SECONDS = 600
TRACK_TOO_LONG = "Source exceeds the 10-minute limit"
INSTRUMENTAL_VERSION = re.compile(
    r"(?:\(\s*instrumental\s*\)|\[\s*instrumental\s*\]|（\s*instrumental\s*）"
    r"|\s+[-–—]\s+instrumental)\s*$", re.IGNORECASE)


class NeedsAttention(ValueError):
    """The song requires intervention before it can be processed."""


class LyricsNeeded(NeedsAttention):
    """Automatic lyric lookup could not supply a usable timed recording."""


class TrackTooLong(ValueError):
    """The source exceeds the configured duration limit."""


def run(*args, timeout=None):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", *map(str, args)], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    if result.returncode:
        details = result.stderr.strip().splitlines() or result.stdout.strip().splitlines()
        raise ValueError(details[-1] if details else "A pipeline stage failed")
    return result.stdout.strip()


def playlist_tracks(link):
    parsed = urlsplit(link)
    playlist = parse_qs(parsed.query).get("list", [""])[0]
    if (parsed.scheme != "https" or parsed.hostname not in
            {"www.youtube.com", "music.youtube.com", "youtube.com"}
            or not re.fullmatch(r"[A-Za-z0-9_-]+", playlist)):
        raise ValueError("Provide a YouTube or YouTube Music playlist URL")
    canonical = "https://www.youtube.com/playlist?list=" + playlist
    lines = run(*yt_dlp_args(), "--flat-playlist", "--ignore-errors",
                "--socket-timeout", "20", "--print", "%(id)s", "--", canonical).splitlines()
    ids = list(dict.fromkeys(line for line in lines if VIDEO_ID.fullmatch(line)))
    if not ids:
        raise ValueError("No accessible songs were found in the playlist")
    return ids


def source_audio(video_id):
    SOURCES.mkdir(parents=True, exist_ok=True)
    audio = SOURCES / f"{video_id}.m4a"
    if not audio.is_file():
        run(*yt_dlp_args(), "--no-playlist", "--no-overwrites",
            "--socket-timeout", "20", "--match-filter", f"duration <=? {MAX_TRACK_SECONDS}",
            "-f", "m4a/bestaudio", "-x", "--audio-format", "m4a",
            "-o", SOURCES / "%(id)s.%(ext)s", "--", YOUTUBE + video_id)
        if not audio.is_file():
            raise TrackTooLong(TRACK_TOO_LONG)
    return audio, audio_duration(audio)


def background_options(video_id, title, artist, override, job):
    if override.get("background"):
        return ["--background", Path(override["background"]).resolve(strict=True)]
    if override.get("cover"):
        return ["--cover", Path(override["cover"]).resolve(strict=True)]
    cover = job / "source-cover.png"
    if not cover.is_file():
        try:
            metadata = json.loads(run(*yt_dlp_args(), "--no-playlist",
                                     "--skip-download", "--dump-single-json", "--socket-timeout", "15",
                                     "--", YOUTUBE + video_id))
        except ValueError:
            metadata = {}
        cover = source_cover(cover, metadata, title, artist)
    if cover:
        return ["--cover", cover]
    print(f"{title}: source artwork unavailable; using a solid background", flush=True)
    return ["--no-background-library"]


class GpuPending(Exception):
    pass


def split_track(audio, args, keep_lead):
    if os.getenv("KTV_GPU_REMOTE") == "1" and args.stem_provider == "mel-band":
        digest = file_digest(audio).hex()
        folder = JOBS.parent / "stems" / f"{digest}-{split.PROVIDERS['mel-band']}"
        if not all((folder / name).is_file() for name in split.STEMS):
            raise GpuPending(digest)
        return folder / split.STEMS[0]
    options = ["--keep-lead"] if keep_lead else []
    if getattr(args, "stem_provider", None):
        options.extend(["--stem-provider", args.stem_provider])
    if args.retry_failed_splits:
        options.append("--retry-failed")
    return Path(run(ROOT / "split.py", audio, *options).splitlines()[-1])


def full_vocal_track(audio):
    digest = file_digest(audio).hex()
    model = split.FULL_VOCAL_MODEL
    folder = JOBS.parent / "stems" / f"{digest}-{model}"
    stem = folder / split.FULL_VOCAL_STEMS[0]
    if not stem.is_file():
        if os.getenv("KTV_GPU_REMOTE") == "1":
            raise GpuPending(f"{model}:{digest}")
        folder.mkdir(parents=True, exist_ok=True)
        with FileLock(str(folder / "job.lock")):
            split.local_split(audio, folder, model=model)
    return stem


def whisper_model(args):
    configured = getattr(args, "whisper_model", None)
    if configured:
        return Path(configured)
    weights = next(iter(sorted((ROOT / "work/models/whisper").glob("*/snapshots/*/model.bin"))), None)
    return weights.parent if weights else None


def reference_lines(title, artist, url, candidates, duration, *, allow_romaji=False):
    yield from vocal_lyric_pages(title, artist, url, allow_romaji=allow_romaji)
    if url:
        return
    # A localized credit can differ from the English Topic channel. Require a
    # unique catalog credit and still check the resulting lyrics against audio.
    credits = {entry["artistName"] for entry in candidates if entry.get("artistName")
               and credit_key(entry.get("trackName") or "") == credit_key(title)
               and abs((entry.get("duration") or 0) - duration) <= 2}
    if len(credits) == 1:
        alternate = credits.pop()
        if credit_key(alternate) != credit_key(artist or ""):
            yield from vocal_lyric_pages(title, alternate)


def subtitle_candidates(title, artist, duration):
    """Search a shared English subtitle but verify the complete title or reading."""
    match = re.fullmatch(r"(?:[A-Za-z][A-Za-z '’]*|[ぁ-ヿ㐀-鿿々]+)\s+[-–—]\s*"
                         r"([A-Za-z0-9]+(?:\s+[A-Za-z0-9]+)+)\s*[-–—]", title.strip())
    if not match or not credit_key(artist):
        return []
    matches = catalog_readings(title, artist, duration, track_name=match[1])
    if not matches:
        # A Japanese-only listing may share no search terms with the title.
        # Check the full reading first even when subtitle search missed it.
        base = re.split(r"\s+[-–—]", title.strip(), maxsplit=1)[0]
        matches = catalog_readings(title, artist, duration, fallback_title=base)
    if len(matches) == 1:
        return matches
    # Keep alternate timing files only for an unambiguous bilingual pair.
    if matches and all("bilingualTitle" in row for row in matches):
        if len({row["trackName"] for row in matches}) == 1:
            return matches
    return []


def bilingual_native_title(name, title):
    """Recognize paired Japanese and Latin titles sharing the full subtitle."""
    parts = re.split(r"\s+[-–—]\s+[-–—]\s+", name.strip())
    if len(parts) != 2:
        return None
    for native, latin in (parts, parts[::-1]):
        if normalized(latin) != normalized(title):
            continue
        pair = re.fullmatch(r"([ぁ-ヿ㐀-鿿々]+)\s+[-–—]\s*(.+)", native)
        source = re.fullmatch(r"[A-Za-z][A-Za-z '’]*\s+[-–—]\s*(.+?)\s*[-–—]", title.strip())
        if pair and source and normalized(pair[2]) == normalized(source[1]):
            return f"{pair[1]} - {source[1]} -"
    return None


def catalog_readings(title, artist, duration, *, fallback_title=None, **filters):
    try:
        records = get_json("https://lrclib.net/api/search", artist_name=artist, **filters)
    except (OSError, ValueError):
        return []
    if not isinstance(records, list):
        return []
    def title_matches(name, expected):
        # Latin listings can also use brackets or waves around a subtitle.
        # The reading matcher only handles Japanese source text.
        if normalized(name) == normalized(expected):
            return True
        if re.search(r"[ぁ-ヿ㐀-鿿々]", expected):
            return False
        return romanized_title_matches(name, expected)

    matches = []
    fallback = []
    bilingual = []
    for entry in records[:20]:
        if not isinstance(entry, dict):
            continue
        name, singer, seconds = entry.get("trackName"), entry.get("artistName"), entry.get("duration")
        if (isinstance(name, str) and isinstance(singer, str)
                and credit_key(singer) == credit_key(artist)
                and isinstance(seconds, (int, float)) and abs(seconds - duration) <= 2):
            if title_matches(name, title):
                matches.append(entry)
            elif native := bilingual_native_title(name, title):
                bilingual.append(dict(entry, trackName=native, bilingualTitle=name))
            elif fallback_title and title_matches(name, fallback_title):
                fallback.append(entry)
    return matches or bilingual or fallback


def recording_candidates(video_id, metadata, duration, override, model):
    """Resolve catalog credits and retain alternate spellings for UtaTen."""
    title, artist = metadata["title"], metadata["artist"]
    reference_aliases = []
    allow_romaji = False
    candidates = lyric_candidates(title, artist)
    automatic_topic = ((metadata.get("channel") or "").endswith(" - Topic")
            and not any(k in override for k in ("artist", "title", "candidate", "utaten_url")))
    # A catalog hit does not establish that its text matches the vocals.
    if (automatic_topic and model is not None and artist and artist.isascii()
            and re.fullmatch(r"[A-Za-z]+", title)):
        allow_romaji = True
    if automatic_topic and not candidates:
        track, singer = music_video_credits(YOUTUBE + video_id, title, topic_id=video_id)
        if singer and (credit_key(track), credit_key(singer)) != (credit_key(title), credit_key(artist)):
            alternate = lyric_candidates(track, singer)
            if alternate:
                title, artist, candidates = track, singer, alternate
            else:
                reference_aliases.append((track, singer))
        if not candidates and model is not None:
            allow_romaji = True
            # A title and duration cannot establish the recording on their own.
            candidates = [entry for entry in lyric_candidates(title, "")
                          if abs((entry.get("duration") or 0) - duration) <= 2]
            # Some catalogs omit a trailing dash-enclosed subtitle.
            # Keep the source credits and require vocal verification.
            subtitle = re.fullmatch(r"(.+?)\s+[-–—]\s*[^–—-]+[-–—]", title.strip())
            if not candidates and artist and subtitle and credit_key(subtitle[1]):
                base = subtitle[1].strip()
                candidates = [entry for entry in lyric_candidates(base, artist)
                              if abs((entry.get("duration") or 0) - duration) <= 2]
                if not candidates:
                    candidates = subtitle_candidates(title, artist, duration)
                    # A unique, duration-checked catalog reading can supply
                    # the native spelling even when its lyrics are missing.
                    # Use it only for reference lookup before vocal matching.
                    if candidates:
                        native = candidates[0]["trackName"].strip()
                        if (re.search(r"[ぁ-ヿ㐀-鿿々]", native)
                                and normalized(native) != normalized(title)
                                and (native, artist) not in reference_aliases):
                            reference_aliases.append((native, artist))
                if (base, artist) not in reference_aliases:
                    reference_aliases.append((base, artist))
    candidates.sort(key=lambda entry: abs((entry.get("duration") or 0) - duration))
    return title, artist, candidates, reference_aliases, allow_romaji


def published_references(title, artist, duration, url, candidates, aliases, allow_romaji):
    """Fetch each reference only after the previous one fails vocal matching."""
    for lines, credit, source in reference_lines(title, artist, url, candidates, duration,
                                                  allow_romaji=allow_romaji):
        yield "UtaTen", lines, credit, source
    if not url:
        for alias in aliases:
            for lines, credit, source in vocal_lyric_pages(*alias, allow_romaji=allow_romaji and alias[1] == artist):
                yield "UtaTen", lines, credit, source


def candidate_references(candidates, provided_lines, artist, provided):
    for entry in candidates[:3]:
        if synced := entry.get("syncedLyrics"):
            try:
                lines = candidate_lines(synced)
            except ValueError:
                continue
            yield "LRCLIB", lines, entry.get("artistName"), ""
    if provided_lines:
        yield "provided" if provided else "LRCLIB", provided_lines, artist, ""
    for entry in candidates[:3]:
        if plain := entry.get("plainLyrics"):
            yield "LRCLIB", plain_lines(plain), entry.get("artistName"), ""


def video_lyric_references(title, artist, aliases, cover, *, published):
    credit_filter = None if cover else artist
    for alias in aliases:
        if credit_key(alias) == credit_key(title) and not (cover and artist):
            continue
        if published:
            for text, credit, url in vocal_lyric_pages(alias, credit_filter):
                yield "UtaTen", text, credit, url, cover
            continue
        entries = lyric_candidates(alias, credit_filter)
        plain_entries = [entry for entry in entries if entry.get("plainLyrics")]
        credits = {credit_key(entry.get("artistName") or "") for entry in plain_entries}
        if len(credits) == 1:
            for plain in dict.fromkeys(entry["plainLyrics"] for entry in plain_entries[:3]):
                yield "LRCLIB", plain_lines(plain), plain_entries[0].get("artistName"), "", cover


def confirmed_video_references(title, artist):
    for song, singer in video_credit_candidates(title, artist):
        for lines, credit, url in vocal_lyric_pages(song, singer, catalog_first=True):
            if isinstance(lines, ConfirmedLyrics) and credit:
                yield "UtaTen", lines, credit, url, False, (lines.title or song, artist or credit)


def timed_lyrics(video_id, audio, duration, args, override, job, *, attribution=None):
    if all(override.get(key) for key in ("title", "artist")):
        metadata = {key: override[key] for key in ("title", "artist")}
    else:
        metadata, _ = lookup_song(video_id, duration, None)
        if any(override[key] != metadata[key] for key in ("title", "artist") if key in override):
            metadata.pop("candidates", None)
        metadata.update({key: override[key] for key in ("title", "artist") if key in override})
    title, artist = metadata["title"], metadata["artist"]
    print(f"KTV_TITLE {video_id} " + " ".join(title.split())[:180], flush=True)
    automatic = not any(key in override for key in ("lyrics", "title", "artist", "candidate", "utaten_url"))
    if automatic and INSTRUMENTAL_VERSION.search(metadata.get("video_title") or title):
        error = LyricsNeeded("Instrumental version marked in source title. Supply a vocal recording.")
        error.public_reason = "this source is labeled instrumental and we need a recording with vocals"
        raise error
    backing = None
    model = whisper_model(args)

    def resolved(lyric, singer):
        if metadata.get("fallback_title") and "title" not in override and title == metadata["title"]:
            name, performer = display_credits(title, singer, metadata.get("channel"))
            return name, singer if "artist" in override else performer, lyric, backing
        return title, singer, lyric, backing

    def align_reference(reference, track, source, *, attempts=None, identity=None):
        label, text, credited, url, cover_reference = reference
        print(f"{video_id}: estimating {label} lyric timing on {source}.", flush=True)
        options = {} if attempts is None else {"attempts": attempts}
        result = transcribe_lines(text, track, duration, model, job,
                                  getattr(args, "nextfire", None), **options)
        if result is None:
            print(f"{video_id}: alignment on {source} did not match enough of the {label} lyrics.", flush=True)
            return None
        lyric = job / "transcription-draft.lrc"
        save_json(lyric, result)
        print(f"{video_id}: accepted {label} timing on {source}.", flush=True)
        if url:
            print(f"{video_id}: lyric text from {url}", flush=True)
        if attribution is not None and cover_reference and credited:
            attribution["cover_lyric_credit"] = " ".join(credited.split())[:160]
            if url:
                attribution["cover_lyric_url"] = url
        if identity:
            return *identity, lyric, backing
        return resolved(lyric, artist or ("" if cover_reference else credited or ""))

    provided = override.get("lyrics")
    video_aliases = []
    cover = False
    if automatic:
        titles, cover = video_lyric_titles(metadata.get("video_title", title), artist,
                                          metadata.get("channel"))
        video_aliases = titles
    lines = []
    candidates = []
    reference_aliases = []
    allow_romaji = False
    if provided:
        lyric = Path(provided).resolve(strict=True)
        content = lyric.read_text(encoding="utf-8-sig")
        lines = plain_lines(content)
        if not lines:
            lines = candidate_lines(content)
    else:
        title, artist, candidates, reference_aliases, allow_romaji = recording_candidates(
            video_id, metadata, duration, override, model)
        if override.get("candidate") is not None:
            try:
                candidates = [get_json(f"https://lrclib.net/api/get/{int(override['candidate'])}")]
            except HTTPError as error:
                if error.code != 404:
                    raise
                candidates = []
        else:
            cached = job / "source.lrc"
            if cached.is_file():
                try:
                    lines = candidate_lines(cached.read_text(encoding="utf-8-sig"))
                except ValueError:
                    print(f"{video_id}: ignoring invalid cached lyrics.", flush=True)
        if not lines and not any(entry.get("syncedLyrics") for entry in candidates):
            print(f"KTV_LYRICS {video_id} no-timing", flush=True)

    failure = None
    if model is not None:
        url = override.get("utaten_url", "")
        available = set()
        tried = set()
        stem = None
        for published in (True, False):
            references = (published_references(title, artist, duration, url, candidates,
                                               reference_aliases, allow_romaji) if published else
                          candidate_references(candidates, lines, artist, provided))
            regular = ((*ref, cover and published and not url, None) for ref in references)
            fallback = ((*ref, None) for ref in
                        video_lyric_references(title, artist, video_aliases, cover, published=published))
            structured = ()
            if automatic and not cover and metadata.get("fallback_title"):
                caption = metadata.get("video_title", title)
                if published:
                    structured = confirmed_video_references(caption, artist)
                elif not lines and not any(entry.get("plainLyrics") or entry.get("syncedLyrics")
                                           for entry in candidates):
                    # Rejected unconfirmed pages and metadata-only rows supply
                    # no usable text. Confirmed pages already stop above.
                    # Keep parsed credits provisional until the vocals match.
                    entries = caption_lyric_candidates(caption, artist, duration)
                    structured = ((*ref, False, (entry["trackName"], artist or entry["artistName"]))
                                  for entry in entries
                                  for ref in candidate_references([entry], [], artist, False))
            attempted = []
            for label, text, credit, page, is_cover, identity in chain(structured, regular, fallback):
                if not published:
                    text = [RUBY.sub(r"\1", line) for line in text]
                if not text:
                    continue
                available.add(label)
                key = tuple(text)
                if key in tried:
                    continue
                tried.add(key)
                reference = label, text, credit, page, is_cover
                if isinstance(text, ConfirmedLyrics):
                    # Whisper supplies timing only. Never substitute another lyric.
                    attempts = []
                    for track, source in ((audio, "original mix"), (None, "full-vocal stem")):
                        accepted = align_reference(reference, track or stem or full_vocal_track(audio),
                                                   source, attempts=attempts, identity=identity)
                        if accepted is not None:
                            return accepted
                    error = LyricsNeeded("Confirmed UtaTen lyrics need timing review: " + page)
                    error.public_reason = "we found the UtaTen lyrics but could not align them to the recording"
                    raise error
                # A Japanese page can also appear verbatim in LRCLIB and
                # be deduplicated below. Keep its mix evidence per page.
                # Filling a gap requires at least two other shared lines.
                pair_page = label == "UtaTen" and len(text) >= 3 and any(
                    KANA.search(line) for line in text)
                attempts = [] if label == "LRCLIB" or pair_page else None
                attempted.append((reference, attempts, identity))
                accepted = align_reference(reference, audio, "original mix", attempts=attempts, identity=identity)
                if accepted is not None:
                    return accepted
            if attempted:
                if stem is None:
                    stem = full_vocal_track(audio)
                for reference, attempts, identity in attempted:
                    accepted = align_reference(reference, stem, "full-vocal stem", attempts=attempts, identity=identity)
                    if accepted is not None:
                        return accepted
        # A provider may change or drop a previously aligned reference.
        # Recover only its text, after current references have had priority.
        if automatic and not cover:
            recovered = checkpoint_reference(job)
            if recovered and tuple(recovered) not in tried:
                available.add("checkpoint")
                reference = "checkpoint", recovered, artist, "", False
                attempts = []
                for track, source in ((audio, "original mix"), (stem, "full-vocal stem")):
                    accepted = align_reference(reference, track or full_vocal_track(audio),
                                               source, attempts=attempts)
                    if accepted is not None:
                        return accepted
        failure = ("the lyric text we found did not match the vocals" if available
                   else "we couldn't find published lyrics or verified subtitles")
        if not provided:
            for provider in ("UtaTen", "LRCLIB"):
                if provider not in available:
                    print(f"KTV_LYRICS {video_id} missing-{provider}", flush=True)
    else:
        print(f"KTV_LYRICS {video_id} no-model", flush=True)

    if not provided:
        print(f"{video_id}: No usable Whisper timing. Trying Japanese subtitles.", flush=True)
        lyric = subtitle_lyrics(video_id, duration, title, artist or "", override, job)
        if lyric is not None:
            if model is None and any(isinstance(text, ConfirmedLyrics)
                    for _, text, _, _ in published_references(
                        title, artist, duration, override.get("utaten_url", ""), candidates,
                        reference_aliases, allow_romaji)):
                raise LyricsNeeded("Confirmed UtaTen lyrics need timing review without Whisper")
            return resolved(lyric, artist or "")
    error = LyricsNeeded("No usable timing from timed LRC, published lyrics with Whisper, or verified subtitles.")
    error.public_reason = failure
    raise error


def checkpoint_reference(job):
    """Require a matching timing record. Its digest checks consistency only."""
    try:
        draft = (job / "transcription-draft.lrc").read_text(encoding="utf-8")
        lines = candidate_lines(draft)
    except (OSError, ValueError):
        return []
    for path in job.glob("verified-timing-*.json"):
        key = path.stem.removeprefix("verified-timing-")
        if not re.fullmatch("[0-9a-f]{64}", key):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(record, dict) and record.get("lrc") == draft
                and record.get("digest") == hashlib.sha256((key + draft).encode()).hexdigest()):
            return lines
    return []


def candidate_lines(source):
    """Discard untrusted timestamps and pronunciations before matching the recording."""
    return [RUBY.sub(r"\1", "".join(part for _, _, part in cue.segments))
            for cue in parse_lrc(source)]


def subtitle_lyrics(video_id, duration, title, artist, override, job):
    captions = job / "source-captions.ja.vtt"
    if not captions.is_file():
        source = YOUTUBE + video_id
        metadata = json.loads(run(*yt_dlp_args(), "--no-playlist",
                                  "--skip-download", "--dump-single-json", "--socket-timeout", "20",
                                  "--", source))
        tracks = metadata.get("subtitles") or {}
        language = next((code for code in ("ja", "ja-JP")
                         if any(track.get("ext") == "vtt" for track in tracks.get(code, []))), None)
        if not language:
            print(f"KTV_LYRICS {video_id} no-subtitles", flush=True)
            return None
        run(*yt_dlp_args(), "--no-playlist", "--skip-download",
            "--socket-timeout", "20", "--write-subs", "--sub-langs", language, "--sub-format", "vtt",
            "-o", job / "source-captions.%(ext)s", "--", source)
        downloaded = job / f"source-captions.{language}.vtt"
        if not downloaded.is_file():
            raise ValueError("YouTube did not deliver the advertised Japanese subtitle track")
        if downloaded != captions:
            downloaded.replace(captions)
    result = caption_lrc(captions.read_text(encoding="utf-8-sig"), duration, title, artist,
                         utaten_url=override.get("utaten_url", ""),
                         ranges=override.get("subtitle_ranges"))
    if result is None:
        print(f"KTV_LYRICS {video_id} rejected-subtitles", flush=True)
        return None
    lyric = job / "subtitle-draft.lrc"
    save_json(lyric, result)
    print(f"{video_id}: using Japanese subtitles from {lyric}", flush=True)
    return lyric


def publish(record, upload_title, channel, previous=None):
    options = ["--replaces", youtube_id(previous["url"])] if previous else []
    url = run(ROOT / "upload.py", "upload", record["video"], "--channel", channel,
              "--title", upload_title, "--privacy", record["privacy"], *options).splitlines()[-1]
    return dict(record, status="uploaded", url=url)


def finish_replacement(state, pending, channel, *, preserve=False):
    transition = json.loads(pending.read_text(encoding="utf-8"))
    if transition.get("preserve", False) is not preserve:
        raise ValueError("Pending upload mode differs. Resume with the original flag.")
    old = transition["previous"]
    record = transition["replacement"]
    record.setdefault("privacy", "private")  # Pending replacements created before visibility was recorded.
    if "url" not in record:
        if file_digest(Path(record["video"])).hex() != record["sha256"]:
            raise ValueError("The pending replacement MP4 changed on disk")
        record = publish(record, transition["upload_title"], channel, old)
        transition["replacement"] = record
        save_json(pending, json.dumps(transition, ensure_ascii=False))
    print(f"{record['title']}: replacement uploaded at {record['url']}", flush=True)
    if preserve:
        archive = state.parent / ("previous-" + channel + "-" + youtube_id(old["url"]) + ".json")
        save_json(archive, json.dumps(old, ensure_ascii=False))
    run(ROOT / "upload.py", "retire", "--channel", channel, "--old", youtube_id(old["url"]),
        "--replacement", youtube_id(record["url"]), "--privacy", record["privacy"],
        *(["--preserve"] if preserve else []))
    save_json(state, json.dumps(record, ensure_ascii=False))
    # A standalone CLI checkout may not have a worker database.
    if (state.parent.parent / f"backlog-{channel}.sqlite3").exists():
        from contextlib import closing
        import backlog
        import housekeeping
        with closing(backlog.open_db(state.parent.parent, channel)) as db:
            backlog.replacement(db, record["id"], old["url"], record["url"])
        housekeeping.confirm(state.parent, channel, record)
    pending.unlink()
    return record


def timing_flags(report):
    return [flag for line in report for flag in line.get("sweep_flags", [])]


def enhance_lyrics(lyric, backing, duration, args, job, mix=None):
    vocals = backing.with_name("lead-vocal.flac")
    models = ["--chinese-model", args.chinese_model] if args.chinese_model else []

    def align(source, timeout=None):
        original = ["--mix", mix] if mix else []
        output = run(ROOT / "align.py", "--vocals", vocals, "--lyrics", source,
                     "--model", args.nextfire, *models, *original, timeout=timeout).splitlines()
        path = Path(output[-1])
        report = json.loads(path.with_name("timing-report.json").read_text(encoding="utf-8"))
        return path, output[-2], report

    path, timing, report = align(lyric)
    flags = timing_flags(report)
    if not any(flag["kind"] == "stretched" for flag in flags):
        return path, timing, flags, []
    duration_ms = round(duration * 1000)
    try:
        print("Checking stretched regions for acoustic repeats (90s limit)", flush=True)
        draft, repairs = json.loads(run(ROOT / "acoustic_repeat.py", lyric, path, vocals,
                                       args.nextfire, ROOT / "work/models/whisper-base",
                                       duration_ms, timeout=90).splitlines()[-1])
        if draft is None:
            return path, timing, flags, []
        candidate = job / "repeat-repair.lrc"
        save_json(candidate, draft)
        revised, revised_timing, revised_report = align(candidate, timeout=240)
    except subprocess.TimeoutExpired:
        print("Optional repeat repair timed out. Keeping baseline alignment.", flush=True)
        return path, timing, flags, []
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        print(f"Repeat repair could not complete: {error}", flush=True)
        return path, timing, flags, []

    revised_flags = timing_flags(revised_report)
    for repair in repairs:
        start, end = repair["start_ms"], repair["end_ms"]
        inserted = [line for line in revised_report if start <= line["original_start_ms"] < end]
        following = next((line for line in revised_report if line["original_start_ms"] >= end
                          and line["route"] != "backing"), None)
        if (len(inserted) != repair["lines"] or any(line["status"] != "enhanced" for line in inserted)
                or following is None or following["status"] != "enhanced"
                or any(flag["kind"] == "stretched" and flag["start_ms"] < end + 2000
                       and flag["end_ms"] > start - 1000 for flag in revised_flags)):
            return path, timing, flags, []
    if len(revised_flags) >= len(flags):
        return path, timing, flags, []
    print(f"Repaired {len(repairs)} omitted lyric repeat(s).", flush=True)
    return revised, revised_timing, revised_flags, repairs


def render_song(lyric, backing, backdrop, override, job):
    options = ["--layout", override.get("layout", "auto")]
    for key in ("title", "artist"):
        if key in override:
            options.append(f"--{key}={override[key] or ''}")
    if "translations" in override:
        data = json.dumps(override["translations"], ensure_ascii=False, sort_keys=True)
        translations = job / ("translations-" + hashlib.sha256(data.encode()).hexdigest() + ".json")
        save_json(translations, data)
        options.extend(["--translations", translations])
    return Path(run(ROOT / "ktv.py", "--audio", backing, "--lyrics", lyric,
                    *backdrop, *options).splitlines()[-1])


def replay(video_id, override, job):
    """Replay the render stage only. Never enter intake, provider or upload paths."""
    if not all(override.get(key) for key in ("lyrics", "backing")):
        raise ValueError("Local replay needs lyrics and backing paths in --options")
    backdrop = ["--no-background-library"]
    for key in ("cover", "background"):
        if override.get(key):
            backdrop = ["--" + key, Path(override[key]).resolve(strict=True)]
            break
    video = render_song(Path(override["lyrics"]).resolve(strict=True),
                        Path(override["backing"]).resolve(strict=True), backdrop, override, job)
    return {"id": video_id, "status": "rendered", "video": str(video)}


def verified_readings(source, job):
    """Fill gaps without a second search or trusting a prior ruby file."""
    import pykakasi

    annotated = furigana.annotate_lrc(source, pykakasi.kakasi())
    if not furigana.preserves_lyrics(annotated, furigana.signature(source)):
        raise ValueError("Dictionary annotation changed verified lyrics or timing")
    output = job / "verified-readings.lrc"
    save_json(output, annotated)
    return output


def process(video_id, args, override, job):
    state = job / ("upload-" + args.channel + ".json") if args.channel else None
    pending = state.with_suffix(".replacement.json") if state else None
    preserve = getattr(args, "reupload", False)
    if pending and pending.is_file():
        if not (args.replace_upload or preserve):
            raise ValueError("A replacement is pending. Rerun with the original replacement flag to finish it.")
        return finish_replacement(state, pending, args.channel, preserve=preserve)
    previous = None
    if state and state.is_file():
        previous = json.loads(state.read_text(encoding="utf-8"))
        if not (args.replace_upload or preserve):
            return previous

    args = copy.copy(args)
    args.stem_provider = split.provider_name(getattr(args, "stem_provider", None) or override.get("stem_provider"))
    (job / "sweep-review.json").unlink(missing_ok=True)
    print(f"{video_id}: checking audio and lyrics", flush=True)
    print(f"KTV_STAGE {video_id} Source", flush=True)
    audio, duration = source_audio(video_id)
    if duration > MAX_TRACK_SECONDS:
        raise TrackTooLong(TRACK_TOO_LONG)
    if (getattr(args, "dispatch_gpu", None) and os.getenv("KTV_GPU_REMOTE") == "1"
            and args.stem_provider == "mel-band"):
        try:
            split_track(audio, args, keep_lead=True)
        except GpuPending as pending:
            args.dispatch_gpu(str(pending))
    print(f"KTV_STAGE {video_id} Lyrics", flush=True)
    attribution = {}
    title, artist, lyric, backing = timed_lyrics(video_id, audio, duration, args, override, job,
                                               attribution=attribution)
    text = lyric.read_text(encoding="utf-8-sig")
    parse_lrc(text)
    print(f"KTV_STAGE {video_id} Readings", flush=True)
    if KANA.search(text) and lyric == job / "transcription-draft.lrc":
        lyric = verified_readings(text, job)
    elif KANA.search(text):
        utaten_url = override.get("utaten_url") or attribution.get("cover_lyric_url", "")
        refresh = override.get("refresh_ruby", True)
        ruby_key = hashlib.sha256(file_digest(lyric) + json.dumps(
            [title, artist, utaten_url, refresh], ensure_ascii=False).encode("utf-8")).hexdigest()
        ruby = job / f"ruby-v6-{ruby_key}.lrc"
        if not ruby.is_file():
            inputs = ["--utaten-url", utaten_url] if utaten_url else []
            if not refresh:
                inputs.append("--no-refresh-ruby")
            run(ROOT / "furigana.py", lyric, ruby, "--title", title, "--artist", artist, *inputs)
        lyric = ruby

    align_requested = bool(args.nextfire and not INLINE.search(text))
    print(f"{title}: preparing backing track", flush=True)
    if backing is None:
        backing = split_track(audio, args, keep_lead=align_requested)
    timing = "provided enhanced" if INLINE.search(text) else "line-level"
    flags, repairs = [], []
    if align_requested:
        print(f"{title}: aligning lyrics", flush=True)
        try:
            lyric, timing, flags, repairs = enhance_lyrics(lyric, backing, duration, args, job, audio)
        except ValueError as error:
            timing = f"line-level fallback: {error}"

    save_json(job / "sweep-review.json", json.dumps(flags))
    print(f"{title}: rendering", flush=True)
    print(f"KTV_STAGE {video_id} Artwork", flush=True)
    backdrop = background_options(video_id, title, artist, override, job)
    print(f"KTV_STAGE {video_id} Render", flush=True)
    video = render_song(lyric, backing, backdrop, dict(override, title=title, artist=artist), job)
    record = {"id": video_id, "title": title, "status": "rendered",
              "video": str(video), "timing": timing, **attribution}
    window = json.loads(video.with_name("end-screen.json").read_text(encoding="utf-8"))
    if window:
        record["end_screen"] = window
        print(f"{title}: end-screen prompt starts at {window['start_seconds']:.3f}s.", flush=True)
    if flags:
        record["sweep_flags"] = flags
    if repairs:
        record["repeat_repairs"] = repairs
    if state:
        if video.with_name("comment.txt").is_file():
            override = dict(override, lyric_comment=video.with_name("comment.txt"))
        record["privacy"] = args.privacy
        record["sha256"] = file_digest(video).hex()
        credit = f"{title} - {artist}" if artist else title
        suffix = " | Karaoke"
        upload_title = credit[:100 - len(suffix)].rstrip() + suffix
        if previous:
            prior_digest = previous.get("sha256")
            if prior_digest is None:
                prior_video = Path(previous["video"])
                if prior_video.is_file():
                    prior_digest = file_digest(prior_video).hex()
            if prior_digest == record["sha256"]:
                previous["sha256"] = prior_digest
                save_json(state, json.dumps(previous, ensure_ascii=False))
                return previous
            record["lyric_comment"] = lyric_comment.prepare(job, lyric, override)
            transition = {"preserve": preserve, "previous": previous, "replacement": record, "upload_title": upload_title}
            save_json(pending, json.dumps(transition, ensure_ascii=False))
            return finish_replacement(state, pending, args.channel, preserve=preserve)
        record["lyric_comment"] = lyric_comment.prepare(job, lyric, override)
        if getattr(args, "prepare_only", False):
            return dict(record, upload_title=upload_title)
        print(f"{title}: uploading as {args.privacy}", flush=True)
        record = publish(record, upload_title, args.channel)
        save_json(state, json.dumps(record, ensure_ascii=False))
    return record


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="YouTube or YouTube Music song or playlist URL")
    parser.add_argument("--channel", help="Opt in to uploads on this channel")
    parser.add_argument("--privacy", choices=VISIBILITIES, default=DEFAULT_VISIBILITY,
                        help="Visibility for new uploads (default: public)")
    parser.add_argument("--options", type=Path, help="JSON mapping of video IDs to lyric and credit overrides")
    parser.add_argument("--local-replay", action="store_true",
                        help="Render only the local backing and lyrics from --options")
    parser.add_argument("--nextfire", type=Path, help="Local NextFire model directory")
    parser.add_argument("--whisper-model", type=Path, help="Local Faster Whisper model directory")
    parser.add_argument("--chinese-model", type=Path, help="Local MMS_FA checkpoint")
    parser.add_argument("--stem-provider", choices=split.PROVIDERS)
    parser.add_argument("--retry-failed-splits", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reupload", action="store_true",
                      help="Upload a changed render and append (deprecated) to the prior video title")
    mode.add_argument("--replace-upload", action="store_true",
                        help="Replace a completed upload when the rendered MP4 changes")
    args = parser.parse_args()
    if args.local_replay and (args.channel or not args.options or urlsplit(args.source).path == "/playlist"):
        parser.error("--local-replay needs one source URL and --options, without --channel")
    if args.channel and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", args.channel):
        parser.error("Enter a valid YouTube channel ID")
    if (args.replace_upload or args.reupload) and not args.channel:
        parser.error("Replacement uploads require --channel")
    try:
        options_text = args.options.read_text(encoding="utf-8-sig") if args.options else "{}"
        options = json.loads(options_text)
        if not isinstance(options, dict) or any(not isinstance(item, dict) for item in options.values()):
            raise ValueError("Options must map video IDs to JSON objects")
        if urlsplit(args.source).path == "/playlist":
            tracks = playlist_tracks(args.source)
        else:
            tracks = [youtube_id(args.source)]
    except (OSError, ValueError) as error:
        parser.exit(1, f"Intake failed: {error}\n")

    results = []
    for track in tracks:
        job = (ROOT / "work" / "local-replay" if args.local_replay else JOBS) / track
        try:
            job.mkdir(parents=True, exist_ok=True)
            with FileLock(str(job / "job.lock"), timeout=0):
                if args.local_replay:
                    result = replay(track, options.get(track, {}), job)
                else:
                    result = process(track, args, options.get(track, {}), job)
                if args.channel and result.get("url"):
                    lyric_comment.finish(job, args.channel, result)
        except (OSError, ValueError, KeyError) as error:
            result = {"id": track, "status": "blocked", "reason": str(error)}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        results.append(result)
    if any(result["status"] == "blocked" for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
