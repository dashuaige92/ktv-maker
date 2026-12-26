"""Japanese sing-along guides shared by the ASS renderer and lyric comments."""

from functools import cache
from itertools import groupby
import re

import ktv

from astra_lyrics import MODEL, translate


def japanese_song(cues):
    # Ignore English refrains when deciding which East Asian language predominates.
    japanese = chinese = 0
    for cue in cues:
        units = ktv.lyric_units("".join(part for _, _, part in cue.segments))
        if ktv.has_japanese(units):
            japanese += 1
        elif any(ktv.HAN.search(text) for _, text in units):
            chinese += 1
    return japanese > chinese


@cache
def converter():
    from pykakasi import kakasi
    return kakasi()


def romanize(cue):
    """Keep tokens together for pronunciation, then map spelling back to the timed segments."""
    units = [(idx, raw, text) for idx, (_, _, part) in enumerate(cue.segments)
             for raw, text in ktv.lyric_units(part)]
    plain = "".join(text for _, _, text in units)
    if not (ktv.HAN.search(plain) or ktv.has_japanese([(raw, text) for _, raw, text in units])):
        return [part for _, _, part in cue.segments]
    tokenizer = ktv.japanese_tokenizer()
    tokens = {t.begin(): t for t in tokenizer.tokenize(plain)} if tokenizer else {}
    words = []
    offset = 0
    for idx, raw, text in units:
        token = tokens.get(offset)
        pos = token.part_of_speech()[0] if token else None
        boundary = pos and pos not in ("助動詞", "接尾辞")
        if not words or (boundary and not words[-1][-1][1].endswith(("っ", "ッ"))):
            words.append([])
        mark = ktv.RUBY.fullmatch(raw)
        kana = mark[2] if mark and not ktv.pinyin_override(raw) else text
        if not mark and pos == "助詞":
            kana = {"は": "wa", "へ": "e", "を": "o"}.get(text, kana)
        if not mark and text == "1" and plain[offset:offset+2] == "1番":
            kana = "いち"
        words[-1].append((idx, kana))
        offset += len(text)

    chunks = [""] * len(cue.segments)
    previous = ""
    for word in words:
        kana = "".join(value for _, value in word)
        if not kana.strip():
            continue
        spelling = "".join(p["hepburn"] if re.search("[ぁ-ヿ一-龯]", p["orig"]) else p["orig"]
                           for p in converter().convert(kana)).strip()
        if not spelling:
            continue
        if previous and spelling[0] not in "-、!?.,？！)）’'ー" and previous not in "('’-":
            chunks[word[0][0]] += " "
        previous = spelling[-1]
        offset = 0
        for idx, value in word:
            start = round(offset * len(spelling) / len(kana))
            offset += len(value)
            chunks[idx] += spelling[start:round(offset * len(spelling) / len(kana))]
    return chunks


def safe_text(text):
    if not isinstance(text, str) or any(c in text for c in "{}\\\r\n"):
        raise ValueError("Translations must be plain single-line text without ASS formatting")
    return text.strip()


def sweep_parts(segments, cue, backing):
    """For a line-timed lead with a parenthetical response, time only the lead spans."""
    unit = 0
    for (a, b, part), (_, _, raw) in zip(segments, cue.segments, strict=True):
        units = ktv.lyric_units(raw)
        mask = {i for i in range(len(units)) if i + unit in backing}
        unit += len(units)
        if not mask or not ktv.lead_lyric(raw, mask).strip():
            yield a, b, part, not mask
            continue
        # Parentheses are retained verbatim by the romanizer. Account for an open
        # response carried over from a preceding segment when finding its limits.
        prefix = "(" if 0 in mask and units[0][1] not in "(（" else ""
        suffix = ")" if len(units)-1 in mask and units[-1][1] not in ")）" else ""
        marked = (prefix + part + suffix).replace("（", "(").replace("）", ")")
        muted = ktv.backing_units([(ch, ch) for ch in marked])
        lead = [i + len(prefix) not in muted for i in range(len(part))]
        total = max(1, sum(lead))
        cursor = elapsed = 0
        for sung, group in groupby(lead):
            size = len(list(group))
            start = a + round((b-a) * elapsed / total)
            if sung:
                elapsed += size
            yield start, a + round((b-a) * elapsed / total), part[cursor:cursor+size], sung
            cursor += size


def ass_size(face):
    """ASS sizes the ascender + descender, while Pillow sizes the em square."""
    metrics = face.font_variant(size=2048).getmetrics()
    return round(face.size * sum(metrics) / 2048, 3)


def advance(face, text):
    # The ASS script uses libass's default unkerned advances.
    return sum(face.getlength(char) for char in text)


class Guides:
    def __init__(self, translations=None, model=MODEL):
        from PIL import ImageFont
        self.translations = dict(translations or {})
        self.model = model
        self.rows = []
        try:
            self.face = ImageFont.truetype("seguisb.ttf", 64)
            self.english = ImageFont.truetype("segoeui.ttf", 35)
            self.family, self.regular = "Segoe UI Semibold", "Segoe UI"
        except OSError:
            self.face = ImageFont.truetype("DejaVuSans-Bold.ttf", 64)
            self.english = ImageFont.truetype("DejaVuSans.ttf", 35)
            self.family, self.regular = "DejaVu Sans Bold", "DejaVu Sans"

        self.romaji_size = ass_size(self.face)
        self.english_size = ass_size(self.english)

    def prepare(self, cues):
        self.rows.clear()
        texts = [ktv.RUBY.sub(r"\1", "".join(s for _, _, s in cue.segments)).strip() for cue in cues]
        missing = [text for text in dict.fromkeys(texts)
                   if text not in self.translations and (ktv.KANA.search(text) or ktv.HAN.search(text))]
        if missing and self.model:
            self.translations.update(translate(texts, missing, self.translations.copy()))
        for cue, text in zip(cues, texts, strict=True):
            parts = romanize(cue)
            english = safe_text(self.translations.get(text, ""))
            if english in ("=", text):
                english = ""
            self.rows.append({"original": text, "english": english, "romaji": "".join(parts).strip(),
                              "segments": [[a, b, part] for (a, b, _), part in zip(cue.segments, parts)]})

    def comment(self):
        blocks = []
        for row in self.rows:
            lines = (row["romaji"], row["english"], row["original"])
            blocks.append("\n".join(dict.fromkeys(line for line in lines if line)))
        return "\n\n".join(blocks)

    def events(self, index, cue, backing, begin, finish, clock):
        row = self.rows[index]
        y = 449 + 325 * (index % 2)
        line = "".join(part for _, _, part in row["segments"])
        width = advance(self.face, line)
        scale = min(100, int(166000 / max(1, width)))
        left = round(1800 - width * scale / 100) if index % 2 else 120

        def event(layer, tags, text):
            return f"Dialogue: {layer},{begin},{finish},KTV,,0,0,0,,{{{tags}}}{text}"

        if row["english"]:
            stretch = min(100, int(166000 / max(1, advance(self.english, row["english"]))))
            yield event(3, rf"\an{6 if index%2 else 4}\pos({1800 if index%2 else 120},{y+61})"
                        rf"\fn{self.regular}\fs{self.english_size}\fscx{stretch}\bord1\shad0\1c&HDAD8D5&", row["english"])
        pos = rf"\an{6 if index%2 else 4}\pos({1800 if index%2 else 120},{y})\fn{self.family}\fs{self.romaji_size}\fscx{scale}\bord2\shad0"
        yield event(2, pos + r"\1c&HFFFFFF&", line)
        # Separate clip intervals keep parenthesized backing vocals unswept.
        prefix = ""
        clip = ""
        offset = 0
        # Allow for fallback glyph widths and overhang at the outer edges.
        # Interior breaks stay tight so backing vocals remain unswept.
        edge = max(0, left - 32)
        for a, b, part, sung in sweep_parts(row["segments"], cue, backing):
            if not sung and clip:
                yield event(3, pos + r"\1c&H6159FF&" + clip, line)
                clip = ""
            prefix += part
            start = edge
            offset += advance(self.face, part)
            edge = left + round(offset * scale / 100)
            if sung and part:
                if not clip:
                    clip = rf"\clip({start},0,{start},1080)"
                    origin = start
                target = edge + (32 if prefix == line else 0)
                clip += rf"\t({max(0,a-clock)},{max(1,b-clock)},\clip({origin},0,{target},1080))"
        if clip:
            yield event(3, pos + r"\1c&H6159FF&" + clip, line)


def backdrop(art, output, foreground=None):
    from PIL import Image, ImageDraw, ImageFilter, ImageOps
    bg = ImageOps.fit(art, (480, 270)).filter(ImageFilter.GaussianBlur(25)).resize((1920, 1080))
    bg = Image.blend(bg, Image.new("RGB", bg.size, "#100f1c"), .62)
    draw = ImageDraw.Draw(bg, "RGBA")
    for y in range(1080):
        draw.line((0, y, 1920, y), (6, 7, 16, int(157 * min(y / 680, 1))))
    cover = ImageOps.contain(art, (850, 374), Image.Resampling.LANCZOS)
    if foreground:
        cover.save(foreground)
    else:
        bg.paste(cover, ((1920 - cover.width) // 2, 24))
    draw.line((280, 725, 1640, 725), (255, 255, 255, 46), 2)
    bg.save(output)
