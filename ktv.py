"""Render a backing track and timed lyrics into a local karaoke video."""

import argparse
from dataclasses import dataclass
from functools import cache
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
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
LYRIC_STRETCH = 1.19
ROW_WIDTH = 1680
SWEEP_LEAD_MS = 250
CHINESE_FONT = Path(__file__).with_name("fonts") / "SourceHanSerifSC-Heavy.otf"
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]")
KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
PINYIN_PREFIX = "py:"
LATIN_WORD = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ]+(?:['’\-‐‑][0-9A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ]+)*")
CHINESE_HINT = re.compile(r"[你们这谁没么欢绕让准备妳這誰沒麼繞讓对过谢请说无]")
STYLE = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: KTV,{font},120,&H00312ABA,&H00FFFFFF,&H00151010,&H80151010,0,0,0,0,122,100,0,0,1,7,3,2,90,90,63,1
Style: Ruby,{font},54,&H00312ABA,&H00FFFFFF,&H00151010,&H80151010,0,0,0,0,100,100,0,0,1,4,1,2,0,0,0,1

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


def parse_lrc(source: str, *, audio_end_ms: int | None = None) -> list[Cue]:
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
            next_start = ordered[index + 1] if index + 1 < len(ordered) else audio_end_ms
            end = next_start if next_start is not None else start + 3500
            if end // 10 > start // 10:
                cues.append(Cue(start, end, [(start, end, line_cues[start])]))
    if not cues:
        raise ValueError("LRC contains no timed lyric cues")
    cues.sort(key=lambda cue: cue.start)
    lyrics = ["".join(text for _, _, text in cue.segments) for cue in cues]
    masks = backing_masks([lyric_units(lyric) for lyric in lyrics])
    lead_cues = [cue for cue, lyric, backing in zip(cues, lyrics, masks)
                 if lead_lyric(lyric, backing).strip()]
    if any(left.end > right.start for left, right in zip(lead_cues, lead_cues[1:])):
        raise ValueError("Lyric timing contains overlapping sung lines")
    return cues


def validate_lyric(lyric: str, number: int) -> None:
    text = RUBY.sub(r"\1", lyric)
    if not lyric or any(char in text for char in '<>{}\\｜《》'):
        raise ValueError(f"LRC line {number} has an empty segment or unsupported markup")
    if any(char in lyric for char in '<>{}\\'):
        raise ValueError(f"LRC line {number} contains unsupported ASS characters")
    for mark in RUBY.finditer(lyric):
        if mark[2].startswith(PINYIN_PREFIX):
            reading = unicodedata.normalize("NFD", mark[2][len(PINYIN_PREFIX):])
            letters = "".join(char for char in reading if not unicodedata.combining(char))
            if not HAN.fullmatch(mark[1]) or not re.fullmatch(r"[a-zA-Z]+", letters):
                raise ValueError(f"LRC line {number} needs one Han character and one pinyin syllable per py: override")


def ass_time(ms: int) -> str:
    seconds, fraction = divmod(ms // 10, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def glyphs(text: str) -> list[str]:
    units = []
    for char in text:
        if units and (unicodedata.category(char).startswith("M") or char == "\u200d" or units[-1].endswith("\u200d")):
            units[-1] += char
        else:
            units.append(char)
    return units


def lyric_units(lyric: str) -> list[tuple[str, str]]:
    """Return markup and display text for each indivisible layout unit."""
    units = []
    cursor = 0
    for mark in RUBY.finditer(lyric):
        units.extend((unit, unit) for unit in glyphs(lyric[cursor:mark.start()]))
        units.append((mark[0], mark[1]))
        cursor = mark.end()
    units.extend((unit, unit) for unit in glyphs(lyric[cursor:]))
    return units


def backing_units(units):
    """Locate balanced ASCII and fullwidth parentheses across lyric segments."""
    pairs = {"(": ")", "（": "）"}
    stack = []
    backing = set()
    for index, (_, visible) in enumerate(units):
        if visible in pairs:
            stack.append((index, pairs[visible]))
        elif stack and visible == stack[-1][1]:
            first, _ = stack.pop()
            backing.update(range(first, index + 1))
    return backing


def backing_masks(rows):
    backing = backing_units([unit for row in rows for unit in row])
    offset = 0
    masks = []
    for row in rows:
        masks.append({index for index in range(len(row)) if offset + index in backing})
        offset += len(row)
    return masks


def lead_lyric(lyric, backing=None):
    units = lyric_units(lyric)
    if backing is None:
        backing = backing_units(units)
    return "".join(raw for index, (raw, _) in enumerate(units) if index not in backing)


def has_japanese(units: list[tuple[str, str]]) -> bool:
    return any(KANA.search(text) or (RUBY.fullmatch(raw) and not pinyin_override(raw))
               for raw, text in units)


def chinese_units(units: list[tuple[str, str]]) -> set[int]:
    """Identify Chinese runs before wrapping, while retaining explicit Japanese ruby."""
    japanese = has_japanese(units)
    chinese = set()
    first = 0
    while first < len(units):
        raw, text = units[first]
        if not is_chinese_candidate(raw, text):
            first += 1
            continue
        end = first + 1
        while end < len(units) and is_chinese_candidate(*units[end]):
            end += 1
        phrase = "".join(text for _, text in units[first:end])
        if not japanese or CHINESE_HINT.search(phrase) or any(
                pinyin_override(raw) for raw, _ in units[first:end]):
            chinese.update(range(first, end))
            if end < len(units) and units[end][1] in "，。！？；：、":
                chinese.add(end)
        first = end
    return chinese


def pinyin_override(raw: str) -> str | None:
    mark = RUBY.fullmatch(raw)
    if mark and mark[2].startswith(PINYIN_PREFIX):
        return unicodedata.normalize("NFC", mark[2][len(PINYIN_PREFIX):])
    return None


def is_chinese_candidate(raw: str, text: str) -> bool:
    return bool(HAN.match(text) and (not RUBY.fullmatch(raw) or pinyin_override(raw)))


def chinese_readings(units: list[tuple[str, str]], chinese: set[int]) -> dict[int, str]:
    # Resolve readings on the complete cue, before wrapping or splitting by timing.
    text = "".join(visible[0] if index in chinese and HAN.match(visible) else " "
                   for index, (_, visible) in enumerate(units))
    if not text.strip():
        return {}
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError as error:
        raise ValueError("Install pypinyin to render Chinese lyrics (python -m pip install pypinyin)") from error
    return {
        index: pinyin_override(units[index][0]) or syllable
        for phrase in re.finditer(r"\S+", text)
        for index, syllable in enumerate(
            lazy_pinyin(phrase[0], style=Style.TONE, errors=lambda chars: [""] * len(chars)),
            start=phrase.start())
    }


@cache
def japanese_tokenizer():
    try:
        from sudachipy import Dictionary

        return Dictionary().create()
    except (ImportError, OSError):
        return None


def break_penalties(text: str) -> dict[int, float]:
    """Prefer punctuation and phrase boundaries, then use ordinary word breaks."""
    tokenizer = japanese_tokenizer() if re.search(r"[ぁ-ヿ]", text) else None
    words = list(tokenizer.tokenize(text)) if tokenizer else []
    penalties = {}
    for index, word in enumerate(words[:-1]):
        before, after = word.part_of_speech()[0], words[index + 1].part_of_speech()[0]
        if after in {"助詞", "助動詞", "接尾辞"}:
            penalty = 0.9
        elif before in {"助詞", "接続詞", "補助記号"}:
            penalty = 0.0
        else:
            penalty = 0.25
        penalties[word.end()] = penalty
    return penalties


def wrap_cue(cue: Cue, measure, *, widths=None, backing=None) -> list[Cue]:
    parts = [lyric_units(text) for _, _, text in cue.segments]
    units = [unit for segment in parts for unit in segment]
    if widths is None:
        widths = [sum(measure(char) for char in glyphs(plain)) for _, plain in units]
    width_at = [0.0]
    for width in widths:
        width_at.append(width_at[-1] + width)
    if width_at[-1] <= ROW_WIDTH:
        return [cue]
    if backing is None:
        backing = backing_units(units)
    lead_width_at = [0.0]
    for index, width in enumerate(widths):
        lead_width_at.append(lead_width_at[-1] + (0 if index in backing else width))
    if max(widths) > ROW_WIDTH:
        raise ValueError("An indivisible lyric or furigana group exceeds the fixed row width")

    plain = "".join(text for _, text in units)
    preferred = break_penalties(plain)
    word_interiors = {offset for word in LATIN_WORD.finditer(unicodedata.normalize("NFC", plain))
                      for offset in range(word.start() + 1, word.end())}
    penalties = [0.0]
    offset = 0
    normalized_offset = 0
    for _, visible in units[:-1]:
        offset += len(visible)
        normalized_offset += len(unicodedata.normalize("NFC", visible))
        before, after = plain[offset - 1], plain[offset]
        penalty = preferred.get(offset, 0.8)
        if before.isspace() or before in "、。！？!?，,；;：:…":
            penalty = 0.0
        if before in "（(「『【《“" or after in "、。！？!?，,；;：:…）)」』】》”ぁぃぅぇぉっゃゅょァィゥェォッャュョー":
            penalty = 2.0
        if normalized_offset in word_interiors:
            penalty = math.inf
        penalties.append(penalty)

    # Minimize row count first, then prefer evenly filled rows and natural breaks.
    count = len(units)
    target = width_at[-1] / math.ceil(width_at[-1] / ROW_WIDTH)
    best = [(count + 1, float("inf"))] * count + [(0, 0.0)]
    breaks = [count] * count
    for first in range(count - 1, -1, -1):
        for stop in range(first + 1, count + 1):
            width = width_at[stop] - width_at[first]
            if width > ROW_WIDTH:
                break
            rows, cost = best[stop]
            imbalance = 6 * ((width - target) / ROW_WIDTH) ** 2
            boundary = penalties[stop] if stop < count else 0
            if math.isinf(boundary) or math.isinf(cost):
                continue
            candidate = (rows + 1, cost + imbalance + boundary)
            if candidate < best[first]:
                best[first], breaks[first] = candidate, stop

    if math.isinf(best[0][1]):
        raise ValueError("A lyric word exceeds the fixed row width")

    # Keep the original enhanced-LRC segment endpoints. Interpolate only where
    # a row break falls inside an existing segment, including line-level LRC.
    spans = []
    first = 0
    for (start, end, _), part in zip(cue.segments, parts):
        stop = first + len(part)
        spans.append((first, stop, start, end))
        first = stop

    rows = []
    first = 0
    span_index = 0
    while first < count:
        stop = breaks[first]
        segments = []
        while span_index < len(spans):
            left, right, start, end = spans[span_index]
            a, b = max(left, first), min(right, stop)
            timing_widths = lead_width_at if lead_width_at[b] > lead_width_at[a] else width_at
            span_width = timing_widths[right] - timing_widths[left]
            if span_width:
                row_start = start + round((end - start) * (timing_widths[a] - timing_widths[left]) / span_width)
                row_end = start + round((end - start) * (timing_widths[b] - timing_widths[left]) / span_width)
            else:
                row_start, row_end = start, end
            text = "".join(raw for raw, _ in units[a:b])
            segments.append((row_start, row_end, text))
            if right <= stop:
                span_index += 1
            if right >= stop:
                break
        row_start = cue.start if first == 0 else segments[0][0]
        rows.append(Cue(row_start, segments[-1][1], segments))
        first = stop
    return rows


def sweep_clip(left, spans, clock):
    """Advance only the highlight, preserving the original ASS event clock."""
    left = round(left)
    initial = edge = left
    transforms = []
    for start, end, target in spans:
        a = start - clock - SWEEP_LEAD_MS
        b = end - clock - SWEEP_LEAD_MS
        if b <= 0:
            initial = target
        else:
            # Rows first displayed mid-sweep must start partially filled.
            if a < 0:
                initial = edge + (target - edge) * (-a) / (b - a)
            transforms.append(rf"\t({max(0,a)},{max(a+1,b)},\clip({left},0,{round(target)},1080))")
        edge = target
    return rf"\clip({left},0,{round(initial)},1080)" + "".join(transforms)


def make_ass(cues: list[Cue], font_file: Path, font_override: str | None = None,
             chinese_font: Path = CHINESE_FONT, *, guides=None) -> str:
    from PIL import ImageFont

    main_face = ImageFont.truetype(str(font_file), 101)
    ruby_face = ImageFont.truetype(str(font_file), 48)
    family, face_style = main_face.getname()
    face_name = family if face_style == "Regular" else f"{family} {face_style}"
    font = font_override or face_name
    if not font.strip() or any(char in font for char in ',\r\n'):
        raise ValueError("Enter one ASS font family")
    chinese_face = ImageFont.truetype(str(chinese_font), 101)
    pinyin_face = ImageFont.truetype(str(chinese_font), 48)
    family, weight = chinese_face.getname()
    chinese_name = f"{family} {weight}" if weight != "Regular" else family

    @cache
    def measure(unit, is_chinese=False):
        face = chinese_face if is_chinese else main_face
        return face.getlength(unit) * LYRIC_STRETCH

    rows = []
    all_units = [[unit for _, _, lyric in cue.segments for unit in lyric_units(lyric)] for cue in cues]
    for cue, units, backing in zip(cues, all_units, backing_masks(all_units)):
        chinese = chinese_units(units)
        readings = chinese_readings(units, chinese)
        widths = [sum(measure(unit, index in chinese) for unit in glyphs(visible))
                  for index, (_, visible) in enumerate(units)]
        cursor = 0
        for row in wrap_cue(cue, measure, widths=widths, backing=backing):
            length = sum(len(lyric_units(text)) for _, _, text in row.segments)
            rows.append((row, {i - cursor for i in chinese if cursor <= i < cursor + length},
                         {i - cursor: reading for i, reading in readings.items()
                          if cursor <= i < cursor + length},
                         {i - cursor for i in backing if cursor <= i < cursor + length},
                         sum(widths[cursor:cursor + length])))
            cursor += length
    cues = [row for row, _, _, _, _ in rows]
    if guides:
        guides.prepare(cues)
    display_starts = []
    for index, cue in enumerate(cues):
        previous_start = cues[index - 1].start if index else 0
        previous_row_end = cues[index - 2].end if index >= 2 else 0
        # libass excludes the event end. Leave three 30 fps frames for a
        # completed sweep, without delaying the next row beyond its onset.
        if guides and index >= 2:
            previous_row_end = min(cue.start, previous_row_end + 100)
        display_starts.append(max(previous_start, previous_row_end, cue.start - 5500))

    events = []
    for index, (cue, chinese, readings, backing, display_width) in enumerate(rows):
        display_start = display_starts[index]
        display_end = cue.end + 650
        if index + 2 < len(cues):
            display_end = min(display_end, display_starts[index + 2])
        begin, finish = ass_time(display_start), ass_time(display_end)
        clock_start = display_start // 10 * 10
        row_y = 780 if index % 2 == 0 else 966
        if guides:
            row_y = 655 if index % 2 == 0 else 980
            events.extend(guides.events(index, cue, backing, begin, finish, clock_start))

        x = 120 if index % 2 == 0 else 1800 - display_width
        items = []
        unit_index = 0
        for start, end, lyric in cue.segments:
            groups = []
            for raw, visible in lyric_units(lyric):
                is_chinese = unit_index in chinese
                reading = readings.get(unit_index)
                is_backing = unit_index in backing
                unit_index += 1
                left = x
                group = []
                mark = RUBY.fullmatch(raw)
                if mark and not is_chinese:
                    reading = mark[2]
                if reading:
                    width = sum(measure(unit, is_chinese) for unit in glyphs(visible))
                    reading_face = pinyin_face if is_chinese else ruby_face
                    ruby_stretch = min(1.05, width / max(1, reading_face.getlength(reading)))
                    reading_width = reading_face.getlength(reading) * round(ruby_stretch * 100) / 100
                    group.append(("Ruby", reading, x + width / 2, row_y - 75, ruby_stretch,
                                  is_chinese, reading_width))
                for unit in glyphs(visible):
                    width = measure(unit, is_chinese)
                    group.append(("KTV", unit, x + width / 2, row_y, LYRIC_STRETCH,
                                  is_chinese, None))
                    x += width
                groups.append((left, x, is_backing, group))

            # A reading uses its base's share of the sung width, even when
            # centered over several characters with a very different width.
            total = sum(hi - lo for lo, hi, muted, _ in groups if not muted)
            elapsed = 0
            a = start
            for left, right, is_backing, group in groups:
                if not is_backing:
                    elapsed += right - left
                b = start + round((end - start) * elapsed / total) if total else end
                for style, text, center, y, scale, chinese_unit, reading_width in group:
                    tags = None
                    if not is_backing:
                        lo, hi = left, right
                        if reading_width is not None:
                            lo = round(center) - reading_width / 2
                            hi = round(center) + reading_width / 2
                        # Cross the glyph bounds linearly, clearing the border at the end.
                        spans = [(a - 1, a, lo), (a, b, hi), (b, b + 1, hi + 14)]
                        tags = sweep_clip(lo - 14, spans, clock_start)
                    items.append((style, text, center, y, scale, chinese_unit, tags))
                a = b

        for style, text, center, y, scale, is_chinese, clip_tags in items:
            is_backing = clip_tags is None
            if not text.strip():
                continue
            position = rf"\an5\pos({round(center)},{y})\fscx{round(scale * 100)}"
            if is_chinese:
                position += rf"\fn{chinese_name}"
            color = "DED8D2" if is_backing else "FFFFFF"
            base = rf"{{{position}\1c&H{color}&}}{text}"
            events.append(f"Dialogue: 0,{begin},{finish},{style},,0,0,0,,{base}")
            if not is_backing:
                swept = rf"{{{position}\3c&HFFFFFF&{clip_tags}}}{text}"
                events.append(f"Dialogue: 1,{begin},{finish},{style},,0,0,0,,{swept}")
    return STYLE.format(font=font) + "\n".join(events) + "\n"


def end_screen_window(ass, duration):
    finishes = []
    for line in ass.splitlines():
        if line.startswith("Dialogue:"):
            hours, minutes, seconds = line.split(",", 3)[2].split(":")
            finishes.append(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    start = round(max(0, duration - 20, max(finishes, default=duration) + 0.25), 3)
    return {"start_seconds": start, "end_seconds": round(duration, 3)} if duration >= 25 and duration - start >= 5 else None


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
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    info = json.loads(probe.stdout)
    if not info.get("streams"):
        raise ValueError("The input file contains no audio stream")
    duration = info["streams"][0].get("duration") or info["format"].get("duration")
    if not duration or duration == "N/A" or float(duration) <= 0:
        raise ValueError("Could not determine the audio duration")
    return float(duration)


def cover_backdrop(cover: Path, output: Path, *, interleaved=False, foreground_path=None) -> None:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    with Image.open(cover) as source:
        art = ImageOps.exif_transpose(source).convert("RGB")
    if interleaved:
        from interleaved import backdrop
        return backdrop(art, output, foreground_path)
    # The blurred surround fills the canvas, while the intact cover stays above the sung rows.
    surround = ImageOps.fit(art, (480, 270), Image.Resampling.LANCZOS)
    surround = surround.filter(ImageFilter.GaussianBlur(19)).resize((1920, 1080), Image.Resampling.BICUBIC)
    backdrop = ImageEnhance.Brightness(surround).enhance(0.37)
    foreground = ImageOps.contain(art, (1520, 634), Image.Resampling.LANCZOS)
    if foreground_path:
        foreground.save(foreground_path)
    else:
        backdrop.paste(foreground, ((1920 - foreground.width) // 2, 40 + (634 - foreground.height) // 2))
    backdrop.save(output)


INTRO_MS = 3000
ART_FADE_MS = 600
CARD_END_MS = INTRO_MS - ART_FADE_MS


def video_cues(source, duration):
    cues = parse_lrc(source, audio_end_ms=round(duration * 1000))
    return [Cue(c.start + INTRO_MS, c.end + INTRO_MS,
                [(a + INTRO_MS, b + INTRO_MS, text) for a, b, text in c.segments])
            for c in cues]


def intro_ass(title, artist, font_file, interleaved):
    from PIL import ImageFont

    center = 205 if interleaved else 345
    lines = []
    for value, size, y in ((title, 92, center - 35), (artist, 56, center + 58)):
        if not value:
            continue
        text = " ".join(value.split()).translate(str.maketrans("\\{}", "＼｛｝"))
        face = ImageFont.truetype(str(font_file), size)
        size = min(size, int(size * 1640 / max(1, face.getlength(text))))
        lines.append(f"Dialogue: 2,0:00:00.00,{ass_time(CARD_END_MS)},KTV,,0,0,0,,"
                     rf"{{\an5\pos(960,{y})\q2\fscx100\fs{max(1, size)}\bord4\1c&HFFFFFF&\fad(150,500)}}{text}" + "\n")
    return "".join(lines)


def render(args: argparse.Namespace) -> Path:
    audio = args.audio.resolve(strict=True)
    background = args.background.resolve(strict=True) if args.background else None
    cover = args.cover.resolve(strict=True) if args.cover else None
    audio_hash = file_digest(audio)
    if background is None and cover is None and args.background_library and args.background_library.is_dir():
        choices = sorted(path for path in args.background_library.iterdir()
                         if path.is_file() and path.suffix.lower() in BACKGROUND_TYPES)
        if choices:
            background = choices[int.from_bytes(audio_hash[:8], "big") % len(choices)].resolve()
    font_file = args.font_file.resolve(strict=True)
    duration = audio_duration(audio)
    source = args.lyrics.read_text(encoding="utf-8-sig")
    cues = video_cues(source, duration)
    duration += INTRO_MS / 1000
    tags = {key.lower(): value for key, value in re.findall(r"(?im)^\s*\[(ti|ar):([^\]\n]+)\]", source)}
    from interleaved import Guides, japanese_song
    guides = None
    layout = getattr(args, "layout", "auto")
    if layout == "interleaved" or (layout == "auto" and japanese_song(cues)):
        options = getattr(args, "translations", None)
        translations = json.loads(options.read_text(encoding="utf-8-sig")) if options else {}
        if not isinstance(translations, dict):
            raise ValueError("Translations must map wrapped lyrics to English text")
        guides = Guides(translations)
    ass = make_ass(cues, font_file, args.font, guides=guides)
    window = end_screen_window(ass, duration)
    title = getattr(args, "title", None)
    artist = getattr(args, "artist", None)
    card = intro_ass(tags.get("ti") if title is None else title,
                     tags.get("ar") if artist is None else artist, font_file, bool(guides))
    ass += card
    if window:
        begin = ass_time(round(window["start_seconds"] * 1000))
        end = ass_time(round(window["end_seconds"] * 1000))
        prompt_y = 562 if guides else 755
        ass += (f"Dialogue: 2,{begin},{end},KTV,,0,0,0,,"
                rf"{{\an5\pos(960,{prompt_y})\fs68\1c&HFFFFFF&}}Want to request a song?"
                r"\N{\fs45}Comment a YouTube or YouTube Music link."
                r"\N{\fs37}Like and subscribe for more karaoke!" + "\n")
    digest = hashlib.sha256(b"ktv-render-v6\0" + audio_hash)
    if guides:
        digest.update(b"interleaved-v1")
    if cover:
        digest.update(b"cover-backdrop-v2\0" + file_digest(cover))
    else:
        digest.update(file_digest(background) if background else b"solid")
    digest.update(file_digest(font_file))
    digest.update(file_digest(CHINESE_FONT))
    digest.update(ass.encode("utf-8"))
    job = args.work_dir.resolve() / digest.hexdigest()
    job.mkdir(parents=True, exist_ok=True)
    (job / "end-screen.json").write_text(json.dumps(window), encoding="utf-8")
    if guides:
        (job / "guide.json").write_text(json.dumps(guides.rows, ensure_ascii=False, indent=2), encoding="utf-8")
        (job / "comment.txt").write_text(guides.comment(), encoding="utf-8")
    output = job / "karaoke.mp4"
    if output.is_file() and output.stat().st_size:
        return output

    still = background is not None and background.suffix.lower() in STILL_IMAGES
    if still:
        video_input = ["-framerate", "30", "-i", str(background)]
    elif background:
        video_input = ["-stream_loop", "-1", "-i", str(background)]
    else:
        video_input = ["-f", "lavfi", "-i", "color=c=0x172238:s=1920x1080:r=30"]
    filters = (
        "scale=1920:1080:force_original_aspect_ratio=increase:force_divisible_by=2,"
        "crop=1920:1080,setsar=1"
    )
    if still:
        filters += ",format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB)"
    filters += ",fps=30,ass=lyrics.ass:fontsdir=fonts"
    with tempfile.TemporaryDirectory(dir=job) as folder:
        scratch = Path(folder)
        if cover:
            cover_backdrop(cover, scratch / "cover.png", interleaved=bool(guides),
                           foreground_path=scratch / "art.png" if card else None)
            if card:
                # Composite before ASS so the lyric rows stay fully visible throughout.
                y = "24" if guides else "(714-h)/2"
                filters = ("[base];movie=art.png,format=rgba,loop=loop=-1:size=1:start=0,"
                           f"settb=1/30,setpts=N,fade=in:st={CARD_END_MS / 1000}:d={ART_FADE_MS / 1000}:alpha=1[art];"
                           f"[base][art]overlay=(W-w)/2:{y}," + filters)
            video_input = ["-framerate", "30", "-i", "cover.png"]
            filters = ("format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/(30*TB)"
                       + ("" if card else ",") + filters)
        fonts_dir = scratch / "fonts"
        fonts_dir.mkdir()
        shutil.copyfile(font_file, fonts_dir / ("selected" + font_file.suffix))
        shutil.copyfile(CHINESE_FONT, fonts_dir / CHINESE_FONT.name)
        (scratch / "lyrics.ass").write_text(ass, encoding="utf-8")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
             *video_input, "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0",
             "-vf", filters, "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
             "-af", f"adelay={INTRO_MS}:all=1", "-c:a", "aac", "-b:a", "192k", "-t", str(duration), "-shortest",
             "-movflags", "+faststart",
             "karaoke.mp4"],
            cwd=scratch,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        (scratch / "karaoke.mp4").replace(output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title")
    parser.add_argument("--artist")
    parser.add_argument("--audio", required=True, type=Path, help="Karaoke backing track")
    parser.add_argument("--lyrics", required=True, type=Path, help="UTF-8 line-level or enhanced LRC")
    parser.add_argument("--layout", choices=("auto", "classic", "interleaved"), default="auto")
    parser.add_argument("--translations", type=Path, help="JSON mapping wrapped lyric lines to English")
    artwork = parser.add_mutually_exclusive_group()
    artwork.add_argument("--background", type=Path, help="Optional video or still photo")
    artwork.add_argument("--cover", type=Path, help="Album artwork to frame above the lyrics")
    library = parser.add_mutually_exclusive_group()
    library.add_argument("--background-library", type=Path, default=Path("work/backgrounds"))
    library.add_argument("--no-background-library", action="store_const", const=None,
                         dest="background_library")
    parser.add_argument("--font-file", type=Path,
                        default=Path(__file__).with_name("fonts") / "ZenOldMincho-Black.ttf")
    parser.add_argument("--font", help="Override the font family name in --font-file")
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    args = parser.parse_args()
    try:
        print(render(args))
    except (ImportError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Render failed: {error}\n")


if __name__ == "__main__":
    main()
