"""Look up YouTube songs and identify timed lyrics candidates."""

import argparse
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from ktv import parse_lrc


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


def lookup_song(video_id: str, duration: float | None, candidate: int | None) -> tuple[dict, str | None]:
    url = f"https://www.youtube.com/watch?v={video_id}"
    metadata = get_json("https://www.youtube.com/oembed", url=url, format="json")
    title, channel = metadata["title"], metadata["author_name"]
    artist = channel.removesuffix(" - Topic") if channel.endswith(" - Topic") else None
    result = {"id": video_id, "title": title, "artist": artist, "channel": channel}
    if artist is None:
        result["status"] = "needs_artist_review"
        return result, None

    records = get_json("https://lrclib.net/api/search", track_name=title, artist_name=artist)
    matches = [record for record in records
               if record.get("trackName", "").casefold() == title.casefold()
               and record.get("artistName", "").casefold() == artist.casefold()
               and record.get("syncedLyrics")]
    if duration is not None:
        matches = [record for record in matches
                   if abs((record.get("duration") or 0) - duration) <= 2]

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
                    handle.write(lyrics)
                result.update(status="lyrics_saved", file=str(args.output))
        except (OSError, ValueError, KeyError) as error:
            result = {"link": link, "status": "error", "message": str(error)}
        print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
