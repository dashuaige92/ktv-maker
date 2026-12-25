"""Add song-specific Japanese readings to an LRC, with a dictionary fallback."""

import argparse
from pathlib import Path
import re

from ktv import INLINE, LINE, RUBY, japanese_tokenizer, parse_lrc
from utaten import reference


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


def numeric_readings(text):
    if re.search(r"\d[一-鿿]", text) and (tokenizer := japanese_tokenizer()):
        for word in tokenizer.tokenize(text):
            base = word.surface()
            reading = as_hiragana(word.reading_form())
            if re.fullmatch(r"\d+[一-鿿]+", base) and re.fullmatch("[ぁ-ゖー]+", reading):
                yield word.begin(), word.end(), reading


def annotate_chunk(text, converter):
    chunks = []
    cursor = 0
    for start, end, reading in numeric_readings(text):
        chunks.extend((dictionary_chunk(text[cursor:start], converter),
                       f"｜{text[start:end]}《{reading}》"))
        cursor = end
    return "".join(chunks) + dictionary_chunk(text[cursor:], converter)


def dictionary_chunk(text, converter):
    tokens = converter.convert(text)
    if "".join(token["orig"] for token in tokens) != text:
        return text
    return "".join(annotate_token(token["orig"], token["hira"]) for token in tokens)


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
            text if protected else annotate_chunk(text, converter)
            for text, protected in chunks
        ))
    return "\n".join(output) + "\n"


def signature(source):
    return [(cue.start, cue.end, [(a, b, RUBY.sub(r"\1", text))
              for a, b, text in cue.segments]) for cue in parse_lrc(source)]


def preserves_lyrics(source, expected):
    try:
        return signature(source) == expected
    except ValueError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--title", default="", help="Song title if absent from LRC metadata")
    parser.add_argument("--artist", default="", help="Artist name if absent from LRC metadata")
    parser.add_argument("--utaten-url", default="", help="Exact UtaTen lyric page")
    parser.add_argument("--refresh-ruby", action=argparse.BooleanOptionalAction, default=True,
                        help="Replace existing readings when the UtaTen text matches (default)")
    args = parser.parse_args()
    try:
        import pykakasi

        source = args.input.read_text(encoding="utf-8-sig")
        try:
            preferred, count, url = reference(source, args.title, args.artist, args.utaten_url, args.refresh_ruby)
        except OSError as error:
            if args.utaten_url and args.refresh_ruby:
                raise
            print(f"UtaTen lookup failed: {error}")
            preferred, count, url = source, 0, None
        expected = signature(source)
        if not preserves_lyrics(preferred, expected):
            print("Skipped UtaTen readings that would change the lyric text or timing.")
            preferred, count, url = source, 0, None
        annotated = annotate_lrc(preferred, pykakasi.kakasi())
        if not preserves_lyrics(annotated, expected):
            print("Skipped dictionary readings that would change the lyric text or timing.")
            annotated = preferred
        cues = parse_lrc(annotated)
        dictionary_count = len(RUBY.findall(annotated)) - len(RUBY.findall(preferred))
        missing = sum(len(KANJI.findall(RUBY.sub("", lyric)))
                      for cue in cues for _, _, lyric in cue.segments)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(annotated)
    except (ImportError, OSError, ValueError) as error:
        parser.exit(1, f"Furigana failed: {error}\n")
    if url:
        print(f"UtaTen readings: {count} ({url}).")
    else:
        print("No matching UtaTen readings found.")
    print(f"Saved {args.output}. Dictionary readings: {dictionary_count}; unannotated kanji groups: {missing}.")


if __name__ == "__main__":
    main()
