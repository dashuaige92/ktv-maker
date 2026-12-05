"""Render an instrumental and enhanced LRC into a local karaoke video."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata


STAMP = r"(\d+):([0-5]\d)(?:\.(\d{1,3}))?"
LINE = re.compile(r"\[" + STAMP + r"\]")
INLINE = re.compile(r"<" + STAMP + r">")
OFFSET = re.compile(r"\[offset:([+-]?\d+)\]", re.IGNORECASE)
METADATA = re.compile(r"\[[a-z]+:.*\]", re.IGNORECASE)
RUBY = re.compile(r"｜([^《》｜]+)《([^《》｜]+)》")
STILL_IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
BACKGROUND_TYPES = STILL_IMAGES | {".mp4", ".mov", ".mkv", ".webm"}
STYLE = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: KTV,{font},108,&H00312ABA,&H00FFFFFF,&H00151010,&H80151010,-1,0,0,0,122,100,0,0,1,7,3,2,90,90,63,1
Style: Ruby,{font},39,&H00312ABA,&H00FFFFFF,&H00151010,&H80151010,-1,0,0,0,100,100,0,0,1,4,1,2,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


@dataclass(frozen=True)
class Cue:
    start: int
    end: int
    segments: list[tuple[int, int, str]]


def stamp_ms(match: re.Match) -> int:
    minute, second, fraction = match.groups()
    return (int(minute) * 60 + int(second)) * 1000 + int((fraction or "").ljust(3, "0"))


def parse_lrc(source: str) -> list[Cue]:
    """Read enhanced cues or approximate one sweep per line."""
    offsets = [int(match[1]) for line in source.splitlines()
               if (match := OFFSET.fullmatch(line.strip()))]
    if len(offsets) > 1:
        raise ValueError("LRC contains multiple offset tags")
    offset = offsets[0] if offsets else 0
    cues = []
    line_cues = {}
    boundaries = set()
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line or METADATA.fullmatch(line):
            continue
        leading = LINE.match(line)
        if leading is None:
            raise ValueError(f"LRC line {number} needs a leading timestamp")
        stamps = [leading]
        while extra := LINE.match(line, stamps[-1].end()):
            stamps.append(extra)
        payload = line[stamps[-1].end():].lstrip()
        starts = [max(0, stamp_ms(mark) + offset) for mark in stamps]
        boundaries.update(starts)
        marks = list(INLINE.finditer(payload))
        if not marks:
            if payload:
                validate_lyric(payload, number)
                for start in starts:
                    if start in line_cues:
                        raise ValueError(f"LRC line {number} repeats a lyric timestamp")
                    line_cues[start] = payload
            continue
        if len(stamps) > 1:
            raise ValueError(f"LRC line {number} combines repeated and inline timestamps")
        if len(marks) < 2 or marks[0].start() != 0 or marks[-1].end() != len(payload):
            raise ValueError(f"LRC line {number} needs inline timestamps and a terminal timestamp")
        start = stamp_ms(leading) + offset
        times = [stamp_ms(mark) + offset for mark in marks]
        if start < 0 or start > times[0] or any(
            right // 10 <= left // 10 for left, right in zip(times, times[1:])
        ):
            raise ValueError(f"LRC line {number} has invalid or non-increasing timing")
        segments = []
        for index, (left, right) in enumerate(zip(marks, marks[1:])):
            lyric = payload[left.end():right.start()]
            validate_lyric(lyric, number)
            segments.append((times[index], times[index + 1], lyric))
        cues.append(Cue(start, times[-1], segments))
    ordered = sorted(boundaries)
    for index, start in enumerate(ordered):
        if start in line_cues:
            next_start = ordered[index + 1] if index + 1 < len(ordered) else start + 3500
            end = min(start + 6000, next_start)
            if end // 10 > start // 10:
                cues.append(Cue(start, end, [(start, end, line_cues[start])]))
    if not cues:
        raise ValueError("LRC contains no timed lyric cues")
    cues.sort(key=lambda cue: cue.start)
    if any(left.end > right.start for left, right in zip(cues, cues[1:])):
        raise ValueError("The single-row preview requires non-overlapping lyric lines")
    return cues


def validate_lyric(lyric: str, number: int) -> None:
    text = RUBY.sub(r"\1", lyric)
    if not lyric or any(char in text for char in '<>{}\\｜《》'):
        raise ValueError(f"LRC line {number} has an empty segment or unsupported markup")
    if any(char in lyric for char in '<>{}\\'):
        raise ValueError(f"LRC line {number} contains unsupported ASS characters")


def text_units(text: str) -> float:
    return sum(0 if unicodedata.combining(char) else
               1 if unicodedata.east_asian_width(char) in "WF" else 0.55
               for char in text)


def ass_time(ms: int) -> str:
    seconds, fraction = divmod(ms // 10, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def make_ass(cues: list[Cue], font: str) -> str:
    if not font.strip() or any(char in font for char in ',\r\n'):
        raise ValueError("Enter one ASS font family")
    events = []
    for cue in cues:
        start_time, end_time = ass_time(cue.start), ass_time(cue.end)
        # libass sizes this face by its line metrics, so a CJK advance is
        # approximately three quarters of the ASS font size at 100% scale.
        advance = 108 * 0.75
        width = advance * 1.22
        text = "".join(RUBY.sub(r"\1", lyric) for _, _, lyric in cue.segments)
        width *= min(1, 1740 / max(1, text_units(text) * width))
        scale = round(width / advance * 100)
        width = advance * scale / 100
        x = 960 - text_units(text) * width / 2
        delay = cue.segments[0][0] // 10 - cue.start // 10
        tags = [rf"{{\fscx{scale}}}"]
        sweep_start = ass_time(cue.segments[0][0])
        if delay:
            pending = rf"{{\fscx{scale}\1c&HFFFFFF&}}{text}"
            events.append(f"Dialogue: 0,{start_time},{sweep_start},KTV,,0,0,0,,{pending}")
        for start, end, lyric in cue.segments:
            plain = RUBY.sub(r"\1", lyric)
            duration = end // 10 - start // 10
            tags.append(rf"{{\kf{duration}}}{plain}")
            for mark in RUBY.finditer(lyric):
                before = RUBY.sub(r"\1", lyric[:mark.start()])
                offset = text_units(before)
                base = text_units(mark[1])
                center = round(x + (offset + base / 2) * width)
                reading_scale = min(100, round(100 * base * width / (39 * text_units(mark[2]))))
                ruby_delay = start // 10 - cue.start // 10 + round(duration * offset / text_units(plain))
                ruby_duration = max(1, round(duration * base / text_units(plain)))
                ruby_start = ass_time(cue.start // 10 * 10 + ruby_delay * 10)
                position = rf"\pos({center},889)\fscx{reading_scale}"
                if ruby_delay:
                    unfilled = rf"{{{position}\1c&HFFFFFF&}}{mark[2]}"
                    events.append(f"Dialogue: 1,{start_time},{ruby_start},Ruby,,0,0,0,,{unfilled}")
                filled = rf"{{{position}\kf{ruby_duration}}}{mark[2]}"
                events.append(f"Dialogue: 1,{ruby_start},{end_time},Ruby,,0,0,0,,{filled}")
            x += text_units(plain) * width
        events.append(
            f"Dialogue: 0,{sweep_start},{end_time},KTV,,0,0,0,,{''.join(tags)}"
        )
    return STYLE.format(font=font) + "\n".join(events) + "\n"


def file_digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def audio_duration(path: Path) -> float:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=duration:format=duration", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    if not info.get("streams"):
        raise ValueError("The instrumental file contains no audio stream")
    duration = info["streams"][0].get("duration") or info["format"].get("duration")
    if not duration or duration == "N/A" or float(duration) <= 0:
        raise ValueError("Could not determine the instrumental duration")
    return float(duration)


def render(args: argparse.Namespace) -> Path:
    audio = args.audio.resolve(strict=True)
    background = args.background.resolve(strict=True) if args.background else None
    audio_hash = file_digest(audio)
    if background is None and args.background_library.is_dir():
        choices = sorted(path for path in args.background_library.iterdir()
                         if path.is_file() and path.suffix.lower() in BACKGROUND_TYPES)
        if choices:
            background = choices[int.from_bytes(audio_hash[:8], "big") % len(choices)].resolve()
    ass = make_ass(parse_lrc(args.lyrics.read_text(encoding="utf-8-sig")), args.font)
    digest = hashlib.sha256(b"ktv-render-v3\0" + audio_hash)
    digest.update(file_digest(background) if background else b"solid")
    digest.update(ass.encode("utf-8"))
    job = args.work_dir.resolve() / digest.hexdigest()
    job.mkdir(parents=True, exist_ok=True)
    output = job / "karaoke.mp4"
    if output.is_file() and output.stat().st_size:
        return output

    duration = audio_duration(audio)
    if background and background.suffix.lower() in STILL_IMAGES:
        video_input = ["-loop", "1", "-framerate", "30", "-i", str(background)]
    elif background:
        video_input = ["-stream_loop", "-1", "-i", str(background)]
    else:
        video_input = ["-f", "lavfi", "-i", "color=c=0x172238:s=1920x1080:r=30"]
    filters = (
        "scale=1920:1080:force_original_aspect_ratio=increase:force_divisible_by=2,"
        "crop=1920:1080,setsar=1,fps=30,ass=lyrics.ass"
    )
    with tempfile.TemporaryDirectory(dir=job) as folder:
        scratch = Path(folder)
        (scratch / "lyrics.ass").write_text(ass, encoding="utf-8")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
             *video_input, "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0",
             "-vf", filters, "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-t", str(duration), "-shortest",
             "-movflags", "+faststart",
             "karaoke.mp4"],
            cwd=scratch,
            check=True,
        )
        (scratch / "karaoke.mp4").replace(output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", required=True, type=Path, help="Instrumental audio file")
    parser.add_argument("--lyrics", required=True, type=Path, help="UTF-8 line-level or enhanced LRC")
    parser.add_argument("--background", type=Path, help="Optional video or still photo")
    parser.add_argument("--background-library", type=Path, default=Path("work/backgrounds"))
    parser.add_argument("--font", default="Microsoft JhengHei")
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    args = parser.parse_args()
    try:
        print(render(args))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Render failed: {error}\n")


if __name__ == "__main__":
    main()
