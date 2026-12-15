"""Convert verified human Japanese subtitles to line-level LRC."""

from html import unescape
import re

from ktv import parse_lrc
from utaten import fetch, normalized, parse_page, reference

VTT_STAMP = r"(?:\d{2,}:)?\d{2}:\d{2}\.\d{3}"
TIMES = re.compile(rf"(?m)^({VTT_STAMP})[ \t]+-->[ \t]+({VTT_STAMP})(?:[ \t].*)?$")
READING = re.compile(r"([一-鿿々]+)[(（]([ぁ-ゖァ-ヺー]+)[)）]")


def milliseconds(value):
    *hours, minutes, seconds = value.split(":")
    whole, fraction = seconds.split(".")
    return ((int(hours[0]) * 60 if hours else 0) + int(minutes)) * 60_000 + int(whole) * 1000 + int(fraction)


def stamp(ms):
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"[{minutes:02d}:{seconds:02d}.{millis:03d}]"


def cues_from_vtt(source, duration_ms):
    for block in re.split(r"\n[ \t]*\n", source.strip()):
        match = TIMES.search(block)
        if match:
            start, end = map(milliseconds, match.groups())
            end = min(end, duration_ms)
            lyric = unescape(re.sub(r"<[^>]+>", "", block[match.end():]))
            if end - start >= 10 and normalized(lyric):
                yield start, end, " ".join(lyric.split())


def line_lrc(cues):
    lines = []
    for index, (start, end, lyric) in enumerate(cues):
        if index + 1 < len(cues) and end > cues[index + 1][0]:
            raise ValueError("Overlapping subtitle cues")
        lines.append(stamp(start) + READING.sub(r"｜\1《\2》", lyric))
        if index == len(cues) - 1 or end < cues[index + 1][0]:
            lines.append(stamp(end))
    return "\n".join(lines) + "\n"


def caption_lrc(source, duration, title, artist, *, utaten_url="", ranges=None):
    cues = list(cues_from_vtt(source, round(duration * 1000)))
    if len(cues) < 3:
        return None
    if ranges is not None:
        if (not isinstance(ranges, list) or not ranges
                or any(not isinstance(span, list) or len(span) != 2
                       or any(type(value) not in (int, float) for value in span)
                       or not 0 <= span[0] < span[1] <= duration for span in ranges)):
            raise ValueError("subtitle_ranges must contain [start, end] pairs in source seconds")
        cues = [cue for cue in cues if any(round(start * 1000) <= cue[0]
                and cue[1] <= round(end * 1000) for start, end in ranges)]
    else:
        probe = "\n".join(stamp(start) + lyric for start, _, lyric in cues)
        _, _, url = reference(probe, title, artist, utaten_url)
        if not url:
            return None
        known, _ = parse_page(fetch(url))
        matches = [cue for cue in cues
                   if len(key := normalized(READING.sub(r"\1", cue[2]))) >= 5 and key in known]
        if len(matches) < len(cues) / 2:
            return None
        cues = matches
    if len(cues) < 3:
        return None
    try:
        result = line_lrc(cues)
        parse_lrc(result)
    except ValueError:
        return None
    return result
