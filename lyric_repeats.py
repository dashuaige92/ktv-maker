"""Propose missing adjacent repeats from two independently timed vocal matches."""

from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import cache

from ktv import KANA, RUBY, lead_lyric, parse_lrc
from lyric_timing import transcript
from subtitle_lyrics import stamp
from utaten import normalized


@dataclass(frozen=True)
class VocalMatch:
    start: int
    end: int
    text: str
    score: float


def find_repeats(source, words, flags, duration_ms):
    from pykakasi import kakasi

    kana = kakasi()

    @cache
    def reading(text):
        return normalized("".join(token["hira"] for token in kana.convert(RUBY.sub(r"\1", text))))

    heard = [(round(start * 1000), round(end * 1000), reading(text)) for start, end, text in words]
    heard = [(a, b, text) for a, b, text in heard if text]
    cues = parse_lrc(source, audio_end_ms=duration_ms)
    texts = [cue.segments[0][2] for cue in cues]
    canonical = [reading(lead_lyric(text)) for text in texts]

    @cache
    def matches(index):
        reference = canonical[index]
        found = []
        if len(reference) < 5:
            return found
        origin = cues[index].start
        for first, (start, _, _) in enumerate(heard):
            if not origin - 1400 <= start <= origin + 13_000:
                continue
            combined = ""
            for _, end, text in heard[first:]:
                combined += text
                if len(combined) > 1.25 * len(reference) or end - start > 7000:
                    break
                if len(combined) < 0.75 * len(reference) or end - start < 250:
                    continue
                score = SequenceMatcher(None, reference, combined, autojunk=False).ratio()
                if score >= 0.73:
                    found.append(VocalMatch(start, end, combined, score))
        return found

    def occurrences(left, right, low, high):
        for first in matches(left):
            if not low <= first.start <= high:
                continue
            if left == right:
                yield (first,)
            else:
                for second in matches(right):
                    if 0 <= second.start - first.end <= 950:
                        yield (first, second)

    proposals = {}
    for flag in flags:
        if flag["kind"] != "stretched":
            continue
        found = []
        for index, cue in enumerate(cues):
            if not 0 <= flag["start_ms"] - cue.start <= 12_000:
                continue
            for size in (1, 2):
                right = index + size - 1
                if (right + 1 >= len(cues) or sum(map(len, canonical[index:right + 1])) < 10
                        or canonical[index:right + 1] == canonical[right + 1:right + 1 + size]):
                    continue
                for first in occurrences(index, right, cue.start - 1000, cue.start + 1400):
                    end = first[-1].end
                    for second in occurrences(index, right, end, end + 1200):
                        last = second[-1].end
                        if not second[0].start - 700 <= flag["start_ms"] <= last + 1100:
                            continue
                        if last < cues[right + 1].start - 250:
                            continue
                        agreement = min(SequenceMatcher(None, a.text, b.text, autojunk=False).ratio()
                                        for a, b in zip(first, second))
                        if agreement < (0.90 if size == 1 else 0.83):
                            continue
                        score = sum(a.score + b.score for a, b in zip(first, second)) / (2 * size)
                        found.append((size, score + agreement, index, right, first, second))
        if found:
            _, score, first_index, right, first, second = max(found, key=lambda item: item[:2])
            current = proposals.get(right)
            if current is None or score > current[0]:
                proposals[right] = (score, first_index, first, second)

    # Adjacent stretched flags can nominate the same local section.
    accepted = []
    for right, (_, first_index, first, second) in sorted(proposals.items()):
        if accepted and (first_index <= accepted[-1][0] or second[0].start < accepted[-1][3][-1].end):
            continue
        accepted.append((right, first_index, first, second))
    return cues, accepted


def repeat_draft(source, enhanced, flags, vocals, model, job, duration_ms):
    if not any(flag["kind"] == "stretched" for flag in flags):
        return None, []
    words = transcript(vocals, model, job, any(KANA.search(line) for line in source.splitlines()))
    cues, proposals = find_repeats(source, words, flags, duration_ms)
    if not proposals:
        return None, []
    aligned = parse_lrc(enhanced, audio_end_ms=duration_ms)
    if len(aligned) != len(cues):
        return None, []

    updated = list(cues)
    insertions = {}
    repairs = []
    for right, first_index, first, second in proposals:
        last = second[-1].end
        following = right + 1
        stop = following
        while stop < len(cues) and cues[stop].start < last + 350:
            stop += 1
        if not 1 <= stop - following <= 2 or stop >= len(cues):
            continue
        available = cues[stop].start - last
        if available < 650 * (stop - following):
            continue
        for index, match in enumerate(first, first_index):
            updated[index] = replace(cues[index], start=match.start, end=match.end)
        for index in range(following, stop):
            # Reserve room for an intervening backing cue when the repeat
            # consumes part of the following lead line's original window.
            trailing = stop - index - 1
            start = last if index == following else cues[stop].start - 650 * (trailing + 1)
            end = cues[stop].start - 650 * trailing
            updated[index] = replace(cues[index], start=start, end=end)
        insertions[right] = [replace(cues[index], start=match.start, end=match.end)
                             for index, match in enumerate(second, first_index)]
        repairs.append({"start_ms": second[0].start, "end_ms": last, "lines": len(second)})
    if not repairs:
        return None, []
    rows = [row for index, cue in enumerate(updated) for row in (cue, *insertions.get(index, []))]
    if any(left.start >= right.start for left, right in zip(rows, rows[1:])):
        return None, []
    output = []
    for index, cue in enumerate(rows):
        output.append(stamp(cue.start) + cue.segments[0][2])
        if index == len(rows) - 1 or cue.end < rows[index + 1].start:
            output.append(stamp(cue.end))
    draft = "\n".join(output) + "\n"
    parse_lrc(draft, audio_end_ms=duration_ms)
    return draft, repairs
