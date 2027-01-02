"""Look up YouTube songs and identify timed lyrics candidates."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from requests import RequestException

from ktv import parse_lrc


PRESENTATION_TAG = r"(?:official(?: music video| video| audio| mv)?|music video|lyric(?:s| video)?|audio|mv|hd|4k|公式)"


COVER_TAG = r"(?:cover|cover version|歌ってみた|歌いました|カバー)"
VIDEO_TAG = rf"(?:{PRESENTATION_TAG}|{COVER_TAG}|a[ -]?capp?ella(?: version)?|(?:original|dance) (?:mv|music video))"
VIDEO_TAG_AT_EDGE = re.compile(rf"^[\s]*[\[(【]\s*({VIDEO_TAG})\s*[\])】]|"
                               rf"[\[(【]\s*({VIDEO_TAG})\s*[\])】]\s*$", re.I)


def display_credits(title, artist, channel=""):
    """Clean presentation metadata only after recording and lyric matching."""
    name = title.strip()
    while name:
        before = name
        name = re.sub(r"\s+#[^\s#]+$", "", name).strip()
        name = re.sub(r"(?:\s+|(?<=[」』]))(?:official\s+(?:music video|mv|audio|lyric video)|mv|music video)$",
                      "", name, flags=re.I).strip()
        if tag := VIDEO_TAG_AT_EDGE.search(name):
            if not re.fullmatch(COVER_TAG, tag[1] or tag[2], re.I):
                name = (name[:tag.start()] + name[tag.end():]).strip()
        if name == before:
            break

    variants, cover = video_lyric_titles(name, artist, "")
    if cover:
        performer = re.search(r"\bcover(?:ed)? by\s+(.+)$", name, re.I)
        if not performer:
            performer = re.match(r"^【([^】]+)】", name) if name.endswith(("歌いました", "歌ってみた")) else None
        if performer and not artist and not re.fullmatch(VIDEO_TAG, performer[1], re.I):
            artist = performer[1].strip()
        return (variants[0] if variants else name) or title, artist

    quoted = re.fullmatch(r"([^「『]+?)\s*[「『](.+)[」』]", name)
    pair = quoted or re.fullmatch(r"(.+?)\s+[-–—|]\s+(.+)", name)
    if pair:
        left, right = pair[1].strip(), pair[2].strip()
        if not artist and channel and credit_key(channel) in (credit_key(left), credit_key(right)):
            artist = channel
        if artist and credit_key(left) == credit_key(artist):
            return right, artist
        elif artist and not quoted and credit_key(right) == credit_key(artist):
            return left, artist
        elif not artist and quoted:
            return right, left
    if artist:
        names = {song for song, singer in video_credit_candidates(name)
                 if credit_key(singer) == credit_key(artist)}
        if len(names) == 1:
            return names.pop(), artist
    return name or title, artist


def video_lyric_titles(title, artist, channel):
    """Return title variants to check as lyric text against the submitted vocals."""
    title = unicodedata.normalize("NFKC", title).strip()
    original = title
    cover = False
    while tag := VIDEO_TAG_AT_EDGE.search(title):
        cover |= bool(re.fullmatch(COVER_TAG, tag[1] or tag[2], re.I))
        title = (title[:tag.start()] + title[tag.end():]).strip()

    japanese_cover = re.search(r"\s*(?:を)?(?:歌ってみた|歌いました)$", title)
    byline = re.search(r"\s+(?:[-–—|]\s*)?(?:cover(?:ed)? by)\s+.+$", title, re.I)
    if suffix := japanese_cover or byline:
        title = title[:suffix.start()].strip()
        cover = True
    if cover:
        performer = re.match(r"^[\[【]([^\]】]+)[\]】]\s*(.+)$", title)
        credits = {credit_key(value) for value in (artist, channel) if value}
        if performer and (japanese_cover or credit_key(performer[1]) in credits):
            title = performer[2]
        pair = re.fullmatch(r"(.+?)\s+[-–—/|]\s+(.+)", title)
        if pair and credit_key(pair[2]) in credits:
            title = pair[1]

    quoted = re.fullmatch(r'["“”「『](.+)["“”」』]', title) if cover else None
    if quoted:
        title = quoted[1].strip()
    variants = [title] if title and title != original else []
    if quoted and (pair := re.fullmatch(r"(.+?)\s+/\s+([ -~]+)", title)):
        if re.search(r"[ぁ-ヿ㐀-鿿]", pair[1]):
            variants.insert(0, pair[1])
    return variants, cover


COLLAB_VIDEO = re.compile(r"(?<=[」』])\s*コラボ(?:レーション)?\s*(?:music\s+video|mv)$", re.I)


THEME_NOTE = re.compile(r"[(\[][^()\[\]]*(?:主題歌|テーマ|opening theme|ending theme)"
                        r"[)\]](?=[」』]?\s*(?:music video|mv|$))", re.I)
EMBEDDED_CREDIT = re.compile(r"ノンクレジット[^【】]*【([^【】]+[「『][^】]+[」』])】$")


def _catalog_caption(name):
    """Remove video promotion around credits before looking for quoted songs."""
    # A show name can itself be quoted, even inside the song's outer quotes.
    name = THEME_NOTE.sub("", name)
    if embedded := EMBEDDED_CREDIT.search(name):
        name = embedded[1]
    name = re.sub(r"^アニメ[「『][^」』]+[」』]\s*×\s*", "", name)
    name = re.sub(r"\s+#[^\s#]+$", "", name).strip()
    name = COLLAB_VIDEO.sub("", name)
    name = re.sub(rf"\s*[\[【(]\s*{PRESENTATION_TAG}\s*[\]】)]$", "", name, flags=re.I)
    suffix = re.search(r"(?:\s+|(?<=[」』]))(?:-\s*)?(?:official\s+|special\s+)?(?:music|lyric) video-?$", name, re.I)
    if suffix and (re.search(r"\s+[-–—/]\s+\S", name[:suffix.start()])
                   or re.fullmatch(r"[^「『]+[「『].+[」』]", name[:suffix.start()])):
        name = name[:suffix.start()]
    name = re.sub(r"\s+MV(?=[「『])", "", name, flags=re.I)
    if nested := re.fullmatch(r"([^「『]+)『(「[^」]+」)』", name):
        name = nested[1] + nested[2]
    return name.strip()


def video_credit_candidates(title, artist=None):
    """Propose song and artist pairs from punctuation, pending catalog verification."""
    name = unicodedata.normalize("NFKC", title).strip()
    prefix = re.compile(r"^(?:\[[^\[\]]+\]|\([^()]+\)|【[^【】]+】)\s*")
    while match := prefix.match(name):
        name = name[match.end():]
    name = _catalog_caption(name)
    # Keep punctuation inside a quoted title, including field separators.
    quotes = r'"[^"]+"|“[^”]+”|‘[^’]+’|「[^」]+」|『[^』]+』'
    separators = r"\s+[/:–—-]\s+|\s*\|\s*"
    quoted = re.search(quotes, name)
    proposals = []
    if quoted:
        song = quoted[0][1:-1].strip()
        before = name[:quoted.start()].strip(" /|:–—-")
        after = name[quoted.end():].strip(" /|:–—-")
        proposals.extend((song, field) for field in (
            artist,
            re.split(separators, after, maxsplit=3)[0],
            re.split(separators, before)[-1],
        ))
    else:
        fields = re.split(separators, name, maxsplit=3)
        if len(fields) == 1 and name.count("/") == 1 and (
                "／" in title or re.search(r"/[^/]+\s+[（(]TVアニメ", title, re.I)):
            fields = [part.strip() for part in name.split("/")]
        if len(fields) >= 2:
            left, right = fields[:2]
            if re.fullmatch(r"#[^#\s]+", left):
                left = left[1:]
            if alias := re.fullmatch(r"([ぁ-ヿ㐀-鿿]+)\s*\([A-Za-z .-]+\)", left):
                left = alias[1]
            proposals.extend(((left, right), (right, left)))
    return list(dict.fromkeys((song, singer) for song, singer in proposals
                             if song and singer and (not artist or collaboration_key(singer) == collaboration_key(artist))))


def credit_key(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def youtube_id(link: str) -> str:
    url = urlsplit(link)
    if url.scheme != "https":
        raise ValueError("Use an HTTPS YouTube song link")
    if url.hostname == "youtu.be":
        video_id = url.path.strip("/")
    elif url.hostname in {"youtube.com", "www.youtube.com", "music.youtube.com"}:
        video_id = parse_qs(url.query).get("v", [""])[0] if url.path == "/watch" else ""
    else:
        video_id = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("Expected a YouTube song URL containing a video ID")
    return video_id


def get_json(endpoint: str, **params):
    query = "?" + urlencode(params) if params else ""
    request = Request(endpoint + query, headers={
        "User-Agent": "KTV-Maker/0.1 (https://github.com/dashuaige92/ktv-maker)",
    })
    with urlopen(request, timeout=12) as response:
        return json.load(response)


def lyric_candidates(title, artist):
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    records = get_json("https://lrclib.net/api/search", **params)
    return [record for record in records
               if credit_key(record.get("trackName") or "") == credit_key(title)
               and (not artist or credit_key(record.get("artistName") or "") == credit_key(artist))]


def collaboration_key(credit):
    return re.sub(r"\s*[✕×&,、]\s*", "×", credit_key(credit))


def caption_lyric_candidates(caption, artist, duration):
    """Share the three-record lyric budget across possible credit orders."""
    matches = []
    pairs = video_credit_candidates(caption)
    normalized = unicodedata.normalize("NFKC", caption).strip()
    for song, singer in pairs:
        if artist and collaboration_key(singer) != collaboration_key(artist):
            continue
        matches.extend(entry for entry in lyric_candidates(song, singer)
                       if entry.get("plainLyrics") or entry.get("syncedLyrics"))
        # For a single promotional credit, use the second query for
        # title-only retrieval while still requiring both exact credits.
        if (not matches and len(pairs) == 1 and credit_key(singer)
                and (re.search("[✕×]", singer) or any(pattern.search(normalized) for pattern in
                        (COLLAB_VIDEO, THEME_NOTE, EMBEDDED_CREDIT)))):
            matches.extend(entry for entry in lyric_candidates(song, None)
                           if collaboration_key(entry.get("artistName") or "") == collaboration_key(singer)
                           and (entry.get("plainLyrics") or entry.get("syncedLyrics")))
    matches.sort(key=lambda entry: abs((entry.get("duration") or 0) - duration))
    return matches[:3]


def synced_candidates(title: str, artist: str, duration: float | None):
    matches = [record for record in lyric_candidates(title, artist) if record.get("syncedLyrics")]
    if duration is not None:
        matches = [record for record in matches
                   if abs((record.get("duration") or 0) - duration) <= 2]
    return matches


def youtube_music_credits(video_id):
    """Prefer the music catalog's localized recording title and artist."""
    try:
        from ytmusicapi import YTMusic
        from ytmusicapi.exceptions import YTMusicError
    except ImportError:
        return None
    try:
        details = YTMusic(language="ja", location="JP").get_song(video_id).get("videoDetails", {})
    except (RequestException, YTMusicError, ValueError):
        return None
    title, artist = details.get("title"), details.get("author")
    if (details.get("videoId") == video_id and title and artist
            and details.get("musicVideoType") in {"MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_ATV"}):
        return title, artist.removesuffix(" - Topic")
    return None


def inferred_lyric_match(title, duration):
    """Resolve credits from title clues when YouTube supplies no artist."""
    title = unicodedata.normalize("NFKC", title).strip()
    title = re.sub(rf"^(?:\s*[\[(【]\s*{PRESENTATION_TAG}\s*[\])】])+", "", title,
                   flags=re.IGNORECASE).strip()
    title = re.sub(rf"(?:\s*[\[(【]\s*{PRESENTATION_TAG}\s*[\])】])+$", "", title,
                   flags=re.IGNORECASE).strip()
    parts = re.split(r"\s+(?:[-–—/|])\s+", title)
    if len(parts) == 2 and all(parts):
        first, second = parts
        searches = [(first, second), (second, first)]
    else:
        searches = []

    matches = []
    for song, artist in searches:
        records = synced_candidates(song, artist, duration)
        if records:
            matches.append((song, artist, records))
    if len(matches) == 1:
        return matches[0]
    if matches or duration is None:
        return title, None, []

    records = synced_candidates(title, "", duration)
    artists = {credit_key(record.get("artistName") or "") for record in records}
    if len(artists) == 1 and "" not in artists:
        return records[0]["trackName"], records[0]["artistName"], records
    return title, None, []


def yt_dlp_args():
    args = ["-m", "yt_dlp", "--ignore-config"]
    session = os.environ.get("KTV_YOUTUBE_COOKIES")
    if session:
        if not Path(session).is_file():
            raise ValueError("Configured YouTube session file is missing")
        args.extend(["--cookies", session])
    return args


def music_video_credits(url, title, *, topic_id=None):
    localized = ["--extractor-args", "youtube:lang=ja"] if topic_id else []
    try:
        result = subprocess.run(
            [sys.executable, "-X", "utf8", *yt_dlp_args(), *localized,
             "--skip-download", "--no-playlist", "--socket-timeout", "12",
             "--dump-single-json", "--", url],
            check=True, capture_output=True, encoding="utf-8", timeout=35,
        )
        metadata = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return title, None
    if topic_id:
        if not isinstance(metadata, dict) or metadata.get("id") != topic_id:
            return title, None
        channel = metadata.get("channel")
        artist = metadata.get("artist")
        if isinstance(channel, str) and channel.endswith(" - Topic"):
            artist = channel.removesuffix(" - Topic")
        track = metadata.get("track") or metadata.get("title")
        if all(isinstance(x, str) and x.strip() for x in (track, artist)):
            return track.strip(), artist.strip()
        return title, None
    if metadata.get("track") and metadata.get("artist"):
        return metadata["track"], metadata["artist"]
    credit = re.fullmatch(r"(.+?)\s+[/／]\s*(.+?)\s*[（(]\s*(?:official(?: music video| mv)?|公式)\s*[）)]",
                          title, re.IGNORECASE)
    if credit:
        return credit[1].strip(), credit[2].strip()
    return title, None


def lookup_song(video_id: str, duration: float | None, candidate: int | None) -> tuple[dict, str | None]:
    url = f"https://www.youtube.com/watch?v={video_id}"
    music = youtube_music_credits(video_id)
    if music:
        title, artist = music
        video_title = title
        try:
            channel = get_json("https://www.youtube.com/oembed", url=url, format="json")["author_name"]
        except (OSError, KeyError, ValueError):
            channel = artist
    else:
        metadata = get_json("https://www.youtube.com/oembed", url=url, format="json")
        title, channel = metadata["title"], metadata["author_name"]
        video_title = title
        artist = channel.removesuffix(" - Topic") if channel.endswith(" - Topic") else None
    if artist is None:
        title, artist = music_video_credits(url, title)
    if artist:
        matches = synced_candidates(title, artist, duration)
    elif video_lyric_titles(video_title, artist, channel)[1]:
        matches = []
    else:
        title, artist, matches = inferred_lyric_match(title, duration)
    result = {"id": video_id, "title": title, "artist": artist, "channel": channel,
              "video_title": video_title}
    if not music and (title == video_title or not artist):
        result["fallback_title"] = True
    if artist is None:
        result["status"] = "needs_artist_review"
        return result, None

    result["status"] = "lyrics_candidates" if matches else "needs_timed_lyrics"
    result["candidates"] = [{key: record.get(key) for key in ("id", "albumName", "duration")}
                            for record in matches]
    if candidate is None:
        return result, None
    selected = next((record for record in matches if record["id"] == candidate), None)
    if selected is None:
        result["status"] = "candidate_not_found"
        return result, None
    lyrics = selected["syncedLyrics"]
    parse_lrc(lyrics)
    return result, lyrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("links", nargs="+")
    parser.add_argument("--duration", type=float, help="Recording duration in seconds")
    parser.add_argument("--candidate", type=int, help="LRCLIB candidate ID to export")
    parser.add_argument("--output", type=Path, help="Path for the selected LRC")
    args = parser.parse_args()
    if bool(args.candidate) != bool(args.output) or (
        (args.output or args.duration is not None) and len(args.links) != 1
    ):
        parser.error("Use --candidate and --output together, and use options with a single link")

    seen = set()
    for link in args.links:
        try:
            video_id = youtube_id(link)
            if video_id in seen:
                continue
            seen.add(video_id)
            result, lyrics = lookup_song(video_id, args.duration, args.candidate)
            if lyrics is not None:
                with args.output.open("x", encoding="utf-8") as handle:
                    for tag, value in (("ti", result["title"]), ("ar", result["artist"])):
                        if value and not re.search(rf"^\[{tag}:", lyrics, re.M | re.I):
                            handle.write(f"[{tag}:{' '.join(value.splitlines())}]\n")
                    handle.write(lyrics)
                result.update(status="lyrics_saved", file=str(args.output))
        except (OSError, ValueError, KeyError) as error:
            result = {"link": link, "status": "error", "message": str(error)}
        print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
