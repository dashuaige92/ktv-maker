"""Add editable dictionary readings to a Japanese LRC file."""

import argparse
from pathlib import Path
import re

from ktv import INLINE, LINE, RUBY, parse_lrc


KANJI = re.compile(r"[㐀-䶿一-鿿々〆〇豈-﫿𠀀-𮯯]+")
PROTECTED = re.compile(f"({RUBY.pattern}|{INLINE.pattern})")


def as_hiragana(text: str) -> str:
    return "".join(chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char for char in text)


def annotate_token(text: str, reading: str) -> str:
    if not KANJI.search(text):
        return text
    parts = KANJI.split(text)
    pattern = "(.+?)".join(re.escape(as_hiragana(part)) for part in parts)
    match = re.fullmatch(pattern, reading)
    if not match:
        return f"｜{text}《{reading}》" if reading and not KANJI.search(reading) else text
    result = [parts[0]]
    for index, kanji in enumerate(KANJI.finditer(text), 1):
        result.extend((f"｜{kanji[0]}《{match[index]}》", parts[index]))
    return "".join(result)


def annotate_lrc(source: str, converter) -> str:
    output = []
    for line in source.splitlines():
        timestamp = LINE.match(line)
        if timestamp is None:
            output.append(line)
            continue
        while extra := LINE.match(line, timestamp.end()):
            timestamp = extra
        chunks = []
        cursor = timestamp.end()
        for protected in PROTECTED.finditer(line, cursor):
            chunks.append((line[cursor:protected.start()], False))
            chunks.append((protected[0], True))
            cursor = protected.end()
        chunks.append((line[cursor:], False))
        output.append(line[:timestamp.end()] + "".join(
            text if protected else "".join(
                annotate_token(token["orig"], token["hira"]) for token in converter.convert(text)
            )
            for text, protected in chunks
        ))
    return "\n".join(output) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        import pykakasi

        source = args.input.read_text(encoding="utf-8-sig")
        annotated = annotate_lrc(source, pykakasi.kakasi())
        cues = parse_lrc(annotated)
        missing = sum(len(KANJI.findall(RUBY.sub("", lyric)))
                      for cue in cues for _, _, lyric in cue.segments)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(annotated)
    except (ImportError, OSError, ValueError) as error:
        parser.exit(1, f"Furigana failed: {error}\n")
    print(f"Saved {args.output}. Review the readings. Kanji groups without readings: {missing}.")


if __name__ == "__main__":
    main()
