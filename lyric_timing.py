"""Estimate line timestamps by matching published lyrics to a Whisper transcript."""

from difflib import SequenceMatcher
import audio_anchors
import hashlib
import os
import json
from pathlib import Path
import re
import unicodedata

from furigana import numeric_readings
from ktv import lead_lyric
from ktv import KANA, LINE, METADATA, RUBY, file_digest, parse_lrc
from subtitle_lyrics import stamp
from upload import save_json


def plain_lines(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()
             and not METADATA.fullmatch(line.strip())]
    return lines if len(lines) >= 3 and not any(LINE.match(line) for line in lines) else []


def join_counter_words(words):
    """Keep Japanese numerals and their counters together for reading conversion."""
    joined = []
    for start, end, text in words:
        if (joined and re.fullmatch(r"[1-9一二三四五六七八九]", joined[-1][2].strip())
                and text.strip() in {"月", "日", "人"}):
            previous_start, _, numeral = joined.pop()
            joined.append((previous_start, end, numeral.strip() + text.strip()))
        else:
            joined.append((start, end, text))
    return joined


def recording_readings(lines, words):
    """Use literal kana only where a unique surrounding phrase identifies the word."""
    transcript_text = "".join(text.strip() for _, _, text in words)
    result = []
    for line in lines:
        def resolve(match):
            if RUBY.fullmatch(match[0]):
                return match[0]
            left = line[:match.start()][-5:]
            right = line[match.end():][:5]
            if min(len(left), len(right)) < 3 or "《" in left + right or "》" in left + right:
                return match[0]
            pattern = re.escape(left) + r"([ぁ-ゖァ-ヺー]{1,10})" + re.escape(right)
            hits = re.findall(pattern, transcript_text)
            if len(hits) == 1:
                return f"｜{match[0]}《{hits[0]}》"
            return match[0]

        result.append(re.sub(RUBY.pattern + r"|\d*[一-鿿々]+", resolve, line))
    return result


def word_anchors(lines, words, japanese):
    spoken = _word_anchors(lines, words, japanese)
    if japanese and any(RUBY.search(line) for line in lines):
        # Whisper may transcribe the written kanji instead of spelling out the sound.
        surface = _word_anchors([RUBY.sub(r"\1", line) for line in lines], words, japanese)
        if surface[1] > spoken[1]:
            return surface
    return spoken


def _word_anchors(lines, words, japanese):
    if japanese:
        from pykakasi import kakasi
        converter = kakasi()
        words = join_counter_words(words)

    def normalize(text):
        text = unicodedata.normalize("NFKC", RUBY.sub(r"\2" if japanese else r"\1", text)).casefold()
        if japanese:
            for start, end, reading in reversed(list(numeric_readings(text))):
                text = text[:start] + reading + text[end:]
            text = re.sub(r"(?<!\d)([1-9])(?=[月日])",
                          lambda match: "一二三四五六七八九"[int(match[1]) - 1], text)
            text = "".join(part["hira"] for part in converter.convert(text))
        return "".join(char for char in text if char.isalnum())

    reference = [normalize(line) for line in lines]
    transcript = []
    spans = []
    for start, end, text in words:
        letters = normalize(text)
        transcript.append(letters)
        for index in range(len(letters)):
            spans.append((start + index * (end - start) / len(letters),
                          start + (index + 1) * (end - start) / len(letters)))
    matcher = SequenceMatcher(None, "".join(reference), "".join(transcript), autojunk=False)
    mapping = {}
    for left, right, size in matcher.get_matching_blocks():
        if size >= 3:
            mapping.update((left + index, right + index) for index in range(size))
    rows = []
    offset = 0
    previous_end = 0
    for line in reference:
        hits = [(pos - offset, mapping[pos]) for pos in range(offset, offset + len(line)) if pos in mapping]
        offset += len(line)
        if not hits or len(hits) < 0.4 * len(line):
            rows.append(None)
            continue
        first, last = hits[0], hits[-1]
        start, end = spans[first[1]][0], spans[last[1]][1]
        if end <= start:
            rows.append(None)
            continue
        pace = min(0.5, (end - start) / (last[0] - first[0] + 1))
        rows.append((max(previous_end, start - first[0] * pace),
                     end + (len(line) - 1 - last[0]) * pace + 0.4,
                     len(hits) / len(line), first[0]))
        previous_end = end
    return rows, len(mapping) / max(1, sum(map(len, reference)))


def match_lines(lines, words, duration, japanese=False):
    rows, coverage = word_anchors(lines, words, japanese)
    return format_matches(lines, rows, coverage, duration)


def format_matches(lines, rows, coverage, duration):
    if coverage < 0.65 or any(row is None for row in rows):
        return None

    output = []
    for index, (line, (start, end, _, _)) in enumerate(zip(lines, rows)):
        following = rows[index + 1][0] if index + 1 < len(rows) else duration
        if round(following * 100) <= round(start * 100):
            return None
        output.append(stamp(round(start * 1000)) + line)
        if following - end > 1:
            output.append(stamp(round(end * 1000)))
    result = "\n".join(output) + "\n"
    try:
        return result if len(parse_lrc(result)) == len(lines) else None
    except ValueError:
        return None


def cpu_threads():
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return max(1, min(int(os.getenv("OMP_NUM_THREADS", "4")), 4, cores or 1))


def transcript(vocals, model, job, japanese):
    from faster_whisper import WhisperModel

    language = "ja" if japanese else None
    weights = (model / "model.bin").stat()
    key = hashlib.sha256(file_digest(vocals) + repr(
        ("whisper-v1", model.resolve(), weights.st_size, weights.st_mtime_ns, language)
    ).encode()).hexdigest()
    cache = job / f"lyric-transcript-{key}.json"
    if cache.is_file():
        words = json.loads(cache.read_text(encoding="utf-8"))
    else:
        words = None
        if os.getenv("KTV_INFERENCE_REMOTE") == "1" and model.name == "08e178d48790749d25932bbc082711ddcfdfbc4f":
            from faster_whisper.audio import decode_audio
            from gpu_inference import remote
            words = remote("medium-ja" if japanese else "medium-auto", decode_audio(str(vocals)))
        if words is None:
            recognizer = WhisperModel(str(model), device="cpu", compute_type="int8", cpu_threads=cpu_threads())
            segments, _ = recognizer.transcribe(str(vocals), language=language, beam_size=5,
                                               word_timestamps=True, condition_on_previous_text=False)
            words = [(word.start, word.end, word.word) for segment in segments for word in segment.words or []]
        save_json(cache, json.dumps(words, ensure_ascii=False))
    return words


def complementary_matches(lines, mix, stem, duration, japanese=False):
    # Both tracks share the recording clock. Require independent evidence
    # for the recording and agreement wherever both have a line.
    primary, coverage = word_anchors(lines, mix, japanese)
    secondary, other = word_anchors(lines, stem, japanese)
    return merge_matches(lines, primary, secondary, coverage, other, duration)


def merge_matches(lines, primary, secondary, coverage, other, duration):
    if min(coverage, other) < 0.65:
        return None
    merged = []
    shared = 0
    for left, right in zip(primary, secondary):
        if left and right:
            if abs(left[0] - right[0]) > 0.75:
                return None
            shared += 1
        else:
            anchor = left or right
            if not anchor or anchor[2] < 0.8 or anchor[3] != 0:
                return None
        merged.append(left or right)
    if shared < 2 or any(a[1] - 0.4 > b[0] + 0.05 for a, b in zip(merged, merged[1:])):
        return None
    return format_matches(lines, merged, coverage, duration)


def exact_phrase(text):
    text = unicodedata.normalize("NFKC", RUBY.sub(r"\1", text)).casefold()
    return "".join(c for c in text if c.isalnum())


def exact_anchors(lines, words, duration, *, paired_short=False):
    # A long substring inside another word can pull a repeated phrase
    # away from its sung position. Require unique whole-word placements.
    starts, ends, parts = {}, {}, []
    offset = 0
    for start, end, word in words:
        part = exact_phrase(word)
        if part:
            starts[offset] = start
            parts.append(part)
            offset += len(part)
            ends[offset] = end
    stream = "".join(parts)
    phrases = [exact_phrase(line) for line in lines]
    if paired_short:
        # Short interjections need two longer anchors and full corroboration.
        if (not all(phrases) or sum(len(p) >= 3 for p in phrases) < 2
                or not any(len(p) < 3 for p in phrases)):
            return None
    elif not phrases or any(len(phrase) < 3 for phrase in phrases):
        return None

    # Earliest and latest complete placements must agree, including repeats.
    placements = []
    indices = []
    cursor = 0
    for index, phrase in enumerate(phrases):
        pos = stream.find(phrase, cursor)
        while pos >= 0 and (pos not in starts or pos + len(phrase) not in ends):
            pos = stream.find(phrase, pos + 1)
        if pos < 0:
            # Only skip absent phrases. An earlier occurrence could mean
            # a missing repeat or a different ordering in this recording.
            if len(phrase) < 3 or phrase in stream:
                return None
            continue
        indices.append(index)
        cursor = pos + len(phrase)
        placements.append((pos, cursor))
    cursor = len(stream)
    for index, (expected, _) in zip(reversed(indices), reversed(placements)):
        phrase = phrases[index]
        pos = stream.rfind(phrase, 0, cursor)
        while pos >= 0 and (pos not in starts or pos + len(phrase) not in ends):
            pos = stream.rfind(phrase, 0, pos + len(phrase) - 1)
        if pos != expected:
            return None
        cursor = pos

    if paired_short and sum(len(phrases[i]) >= 3 for i in indices) < 2:
        return None
    rows = [None] * len(lines)
    previous_end = 0
    for index, (left, right) in zip(indices, placements):
        start, end = starts[left], ends[right]
        if not previous_end <= start < end <= duration:
            return None
        rows[index] = (start, end + 0.4, 1.0, 0)
        previous_end = end
    coverage = sum(len(phrases[i]) for i in indices) / sum(map(len, phrases))
    return rows, coverage


def paired_kana_timing(lines, mix, stem, duration):
    # Short kana lines can fall below the three-character matching block
    # minimum. Require unique whole-word placements on both recordings.
    def fold(text):
        return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c
                       for c in exact_phrase(text))

    keys = [fold(line) for line in lines]
    rows = []
    for words in (mix, stem):
        track = [(start, end, fold(word)) for start, end, word in words]
        anchors = exact_anchors(keys, track, duration, paired_short=True)
        if not anchors or anchors[1] != 1.0:
            return None
        rows.append(anchors[0])
    return merge_matches(lines, *rows, 1.0, 1.0, duration)


def exact_line_timing(lines, words, duration, stem=None):
    primary = exact_anchors(lines, words, duration)
    if primary and all(primary[0]):
        return format_matches(lines, *primary, duration)
    if stem is None:
        return None
    secondary = exact_anchors(lines, stem, duration)
    if secondary and all(secondary[0]):
        return format_matches(lines, *secondary, duration)
    if primary and secondary:
        return merge_matches(lines, primary[0], secondary[0], primary[1], secondary[1], duration)
    return None


def token_anchors(lines, words, duration, *, partial=False, split_compounds=False):
    """Allow short insertions only when every published word has one placement."""
    def tokens(text):
        text = unicodedata.normalize("NFKC", RUBY.sub(r"\1", text)).casefold()
        if split_compounds:
            # Whisper may separate both halves of a hyphenated compound.
            text = re.sub(r"(?<=\w)[‐‑–—-](?=\w)", " ", text)
        return ["".join(c for c in part if c.isalnum()) for part in text.split()]

    groups = [list(filter(None, tokens(line))) for line in lines]
    if not groups or any(sum(map(len, group)) < 3 for group in groups):
        return None
    stream = []
    for start, end, word in words:
        parts = list(filter(None, tokens(word)))
        if len(parts) > 1:
            return None
        if parts:
            stream.append((parts[0], start, end))

    if partial:
        # Recover a word split across touching Whisper timestamps even
        # when an insertion elsewhere prevents exact phrase matching.
        # Never consume a reference token or choose between overlapping joins.
        vocabulary = {word for group in groups for word in group}
        joined = []
        consumed = 0
        for i, (left, start, end) in enumerate(stream):
            if left not in vocabulary and 0 <= start < end <= duration:
                combined = left
                stop = end
                for j in range(i + 1, min(i + 3, len(stream))):
                    right, onset, finish = stream[j]
                    if right in vocabulary or not stop == onset < finish <= duration:
                        break
                    combined += right
                    stop = finish
                    if combined in vocabulary:
                        # Also check starts inside a previous join and longer
                        # alternatives at the same start before accepting it.
                        if i < consumed:
                            return None
                        joined.append((combined, start, stop))
                        consumed = j + 1
            if i >= consumed:
                joined.append((left, start, end))
        stream = joined

        # Skip only wholly absent lines. A partial phrase or missing
        # occurrence of a repeated line must still fail the placement test.
        heard = {word for word, _, _ in stream}
        total = sum(len(token) for group in groups for token in group)
        groups = [group if heard.intersection(group) else [] for group in groups]
    expected = [token for group in groups for token in group]
    positions = []
    cursor = 0
    for token in expected:
        while cursor < len(stream) and stream[cursor][0] != token:
            cursor += 1
        if cursor == len(stream):
            return None
        positions.append(cursor)
        cursor += 1
    cursor = len(stream)
    for token, pos in zip(reversed(expected), reversed(positions)):
        cursor -= 1
        while cursor > pos and stream[cursor][0] != token:
            cursor -= 1
        if cursor != pos:
            return None

    rows = []
    offset = 0
    previous = 0
    for group in groups:
        if not group:
            rows.append(None)
            continue
        indices = positions[offset:offset + len(group)]
        offset += len(group)
        if indices[-1] - indices[0] + 1 > len(group) + 1:
            return None
        for i, pos in enumerate(indices):
            _, start, end = stream[pos]
            if not previous <= start < end <= duration:
                return None
            if i and pos > indices[i - 1] + 1 and start - previous > 1:
                return None
            previous = end
        rows.append((stream[indices[0]][1], previous + 0.4, 1.0, 0))
    if partial:
        return rows, sum(map(len, expected)) / total
    return rows


def partial_anchors(lines, words, duration):
    # A split word can make the token pass mark a whole line absent.
    # Prefer exact phrases only if they retain every existing placement.
    tokens = token_anchors(lines, words, duration, partial=True)
    if not tokens and any(re.search(r"(?<=\w)[‐‑–—-](?=\w)", line) for line in lines):
        tokens = token_anchors(lines, words, duration, partial=True, split_compounds=True)
    exact = exact_anchors(lines, words, duration)
    if not tokens:
        return exact
    if exact and exact[1] > tokens[1] and all(
            token is None or token == phrase
            for token, phrase in zip(tokens[0], exact[0])):
        return exact
    return tokens


def lead_anchors(leads, words, duration):
    if any(len(exact_phrase(line)) < 3 for line in leads):
        # Require unique whole words and two longer leads on each track.
        return exact_anchors(leads, words, duration, paired_short=True)
    # A brief ad-lib can interrupt an otherwise complete lead.
    exact = exact_anchors(leads, words, duration)
    if exact and exact[1] == 1.0:
        return exact
    rows = token_anchors(leads, words, duration)
    return (rows, 1.0) if rows else None


def spelling_key(text):
    # Fold Latin accents and kana script only for comparison. Keep Japanese
    # voicing marks and the original published display text.
    result = []
    for char in exact_phrase(text):
        if "ァ" <= char <= "ヶ":
            char = chr(ord(char) - 0x60)
        elif unicodedata.name(char, "").startswith("LATIN "):
            char = unicodedata.normalize("NFD", char)[0]
        result.append(char)
    return "".join(result)


def expand_contractions(text):
    # Leave ambiguous endings like 's and 'd intact.
    text = re.sub(r"\bi['’]m\b", "i am", text, flags=re.I)
    text = re.sub(r"\b(you|we|they)['’]re\b", r"\1 are", text, flags=re.I)
    return re.sub(r"\b(i|you|we|they)['’]ve\b", r"\1 have", text, flags=re.I)


def contraction_matches(lines, mix, stem, duration):
    expanded = [expand_contractions(line) for line in lines]
    short = any(len(exact_phrase(line)) < 3 for line in lines)
    changed = expanded != list(lines)
    rows = []
    for track in (mix, stem):
        words = [(a, b, expand_contractions(word)) for a, b, word in track]
        changed |= any(new != old for (_, _, new), (_, _, old) in zip(words, track))
        anchors = exact_anchors(expanded, words, duration, paired_short=short)
        if not anchors or anchors[1] != 1.0:
            return None
        rows.append(anchors[0])
    if not changed:
        return None
    return merge_matches(lines, rows[0], rows[1], 1.0, 1.0, duration)


def spelling_matches(lines, mix, stem, duration):
    keys = [spelling_key(line) for line in lines]
    if sum(len(key) >= 3 for key in keys) < 2:
        return None
    short = any(len(key) < 3 for key in keys)
    tracks = []
    changed = keys != [exact_phrase(line) for line in lines]
    for words in (mix, stem):
        folded = [(a, b, spelling_key(word)) for a, b, word in words]
        changed |= any(key != exact_phrase(word)
                       for (_, _, key), (_, _, word) in zip(folded, words))
        tracks.append(folded)
    if not changed:
        return None
    rows = []
    for track in tracks:
        anchors = exact_anchors(keys, track, duration, paired_short=short)
        if not anchors or anchors[1] != 1.0:
            return None
        rows.append(anchors[0])
    return merge_matches(lines, rows[0], rows[1], 1.0, 1.0, duration)


def transcribe_lines(lines, vocals, duration, model, job, nextfire=None, *, attempts=None):
    japanese = any(KANA.search(line) for line in lines)
    words = transcript(vocals, model, job, japanese)
    checkpoint = Path(__file__).parent / "work/models/mms-fa/model.pt"
    use_anchors = not japanese and nextfire and checkpoint.is_file()
    # Resolve the current reference and transcript first. A raw LRC alone
    # can never satisfy this checkpoint, including after a GPU handoff.
    cache = None
    if isinstance(vocals, Path) and vocals.is_file() and job:
        inputs = [file_digest(Path(__file__)).hex(), file_digest(vocals).hex(),
                  duration, str(model), str(nextfire), lines, words, attempts]
        if use_anchors:
            inputs.extend([file_digest(Path(audio_anchors.__file__)).hex(), checkpoint.stat().st_mtime_ns])
        key = hashlib.sha256(json.dumps(inputs, ensure_ascii=False).encode()).hexdigest()
        cache = Path(job) / f"verified-timing-{key}.json"
        if cache.is_file():
            try:
                saved = json.loads(cache.read_text(encoding="utf8"))
                result = saved["lrc"]
                if hashlib.sha256((key + result).encode()).hexdigest() == saved["digest"]:
                    parse_lrc(result)
                    return result
            except (ValueError, TypeError, KeyError, OSError):
                pass
    result = None
    if use_anchors:
        try:
            result = audio_anchors.refine(lines, words, duration, vocals, checkpoint, cpu_threads())
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            print(f"Audio anchors unavailable: {error}", flush=True)
    if result is None:
        result = match_recording(lines, words, japanese, vocals, duration, nextfire, attempts)
    if result and cache:
        digest = hashlib.sha256((key + result).encode()).hexdigest()
        save_json(cache, json.dumps(dict(lrc=result, digest=digest)))
    return result


def match_recording(lines, words, japanese, vocals, duration, nextfire, attempts):
    if japanese:
        lines = recording_readings(lines, words)
    result = match_lines(lines, words, duration, japanese)
    previous = attempts[0] if attempts else None
    if result is None and not japanese and attempts is not None:
        if attempts:
            result = complementary_matches(lines, attempts[0], words, duration)
            if result is None:
                result = exact_line_timing(lines, attempts[0], duration, words)
            if result is None:
                primary = token_anchors(lines, attempts[0], duration)
                secondary = token_anchors(lines, words, duration)
                if primary and secondary:
                    result = merge_matches(lines, primary, secondary, 1.0, 1.0, duration)
                elif primary or secondary:
                    # One transcript has every word with a short insertion.
                    # The other may omit a line but still corroborate the rest.
                    partial = exact_anchors(lines, words if primary else attempts[0], duration)
                    if partial:
                        rows, coverage = partial
                        result = merge_matches(lines, primary or secondary, rows,
                                               1.0, coverage, duration)
                if result is None:
                    mix = partial_anchors(lines, attempts[0], duration)
                    stem = partial_anchors(lines, words, duration)
                    if mix and stem:
                        result = merge_matches(lines, mix[0], stem[0], mix[1], stem[1], duration)
        else:
            attempts.append(words)
    if result is None and japanese and attempts is not None:
        if attempts:
            result = complementary_matches(lines, attempts[0], words, duration, japanese=True)
            if result is None:
                # Repeated passages can pull the character matcher off course.
                # Verify written forms at word boundaries on both tracks.
                mix = exact_anchors(lines, attempts[0], duration)
                stem = exact_anchors(lines, words, duration)
                if mix and stem:
                    result = merge_matches(lines, mix[0], stem[0], mix[1], stem[1], duration)
        else:
            attempts.append(words)
    if result is None and previous is not None:
        mix = exact_anchors(lines, previous, duration, paired_short=True)
        if mix:
            stem = exact_anchors(lines, words, duration, paired_short=True)
            if stem:
                # Both tracks must place every short line. Count only longer
                # shared phrases toward the two independent timing anchors.
                shared_long = sum(
                    left is not None and right is not None and
                    len(exact_phrase(line)) >= 3
                    for line, left, right in zip(lines, mix[0], stem[0]))
                if shared_long >= 2:
                    result = merge_matches(lines, mix[0], stem[0], mix[1], stem[1], duration)
    if result is None and previous is not None and japanese:
        result = paired_kana_timing(lines, previous, words, duration)
    if result is None and previous is not None:
        # Backing responses may be absent from both transcripts. Keep the
        # published display text and require every lead on both tracks.
        leads = [lead_lyric(line) for line in lines]
        if leads != list(lines):
            mix = lead_anchors(leads, previous, duration)
            stem = lead_anchors(leads, words, duration)
            if mix and stem and mix[1] == stem[1] == 1.0:
                result = merge_matches(lines, mix[0], stem[0], mix[1], stem[1], duration)
            elif stem and stem[1] == 1.0 and all(exact_phrase(line) for line in leads):
                # The mix may contain the published responses in full while
                # the isolated vocal has only the lead. Use lead onsets.
                full = exact_anchors(lines, previous, duration,
                                     paired_short=any(len(exact_phrase(line)) < 3
                                                      for line in lines))
                if full and full[1] == 1.0:
                    result = merge_matches(lines, stem[0], full[0], 1.0, 1.0, duration)
    if result is None and previous is not None:
        result = spelling_matches(lines, previous, words, duration)
    if result is None and previous is not None and not japanese:
        result = contraction_matches(lines, previous, words, duration)
    if result is None and japanese and nextfire:
        result = acoustic_line_timing(lines, words, vocals, Path(nextfire), duration)
    return result


def acoustic_line_timing(lines, words, vocals, model, duration):
    """Fill gaps in Japanese transcript timing with a whole-recording CTC path."""
    import torch
    from lyric_align import AlignmentConfig, ModelPaths
    from lyric_align.languages import LANGUAGES
    from lyric_align.stages import _ctc_inference, _decode_audio, _forced_align

    anchors, coverage = word_anchors(lines, words, japanese=True)
    confident = [(index, row[0]) for index, row in enumerate(anchors)
                 if row is not None and row[2] >= 0.75 and row[3] <= 1]
    if coverage < 0.4 or len(confident) < 6:
        return None
    print("Refining incomplete transcript anchors with whole-song NextFire alignment.", flush=True)
    torch.set_num_threads(cpu_threads())
    config = AlignmentConfig(models=ModelPaths(ctc_model_path=model))
    from gpu_inference import ctc
    infer, vocab, blank = ctc(config, _ctc_inference)
    profile = LANGUAGES["ja-en"]
    tokens, boundaries = [], [0]
    for line in lines:
        surface = RUBY.sub(r"\2", line)
        reading = profile.read(surface, config.g2p_backend)
        labels, _, _ = profile.target({"text": surface, "reading": reading.text,
                                       "surface_spans": reading.spans}, vocab)
        tokens.extend(vocab[label["text"]] for label in labels)
        boundaries.append(len(tokens))
    if any(a == b for a, b in zip(boundaries, boundaries[1:])):
        return None

    rate = config.sample_rate
    audio = _decode_audio(vocals, config.ffmpeg_path, rate)
    # NextFire's convolutional stride is 320 samples at 16 kHz. Overlap chunks
    # for model context, keeping just the center frames on the shared time grid.
    stride = rate // 50
    emissions = []
    with torch.inference_mode():
        for start in range(0, len(audio), 15 * rate):
            end = min(len(audio), start + 15 * rate)
            left, right = max(0, start - rate), min(len(audio), end + rate)
            if right - left < 400:
                break
            chunk = infer(audio[left:right])
            emissions.append(chunk[(start - left) // stride:(end - left) // stride].cpu())
    spans, _ = _forced_align(torch.cat(emissions), tokens, blank)
    ranges = [(spans[a][0] * 20, spans[b-1][1] * 20)
              for a, b in zip(boundaries, boundaries[1:])]
    if any(end <= start or end > round(duration * 1000) for start, end in ranges):
        return None

    agreeing = [i for i, start in confident if abs(ranges[i][0] / 1000 - start) <= 2.5]
    print(f"Whole-song alignment agreed with {len(agreeing)}/{len(confident)} confident Whisper anchors.",
          flush=True)
    if len(agreeing) < 0.7 * len(confident) or len({3 * i // len(lines) for i in agreeing}) < 3:
        return None
    result = []
    for index, ((start, end), line) in enumerate(zip(ranges, lines)):
        result.append(stamp(start) + line)
        following = ranges[index + 1][0] if index + 1 < len(ranges) else round(duration * 1000)
        if following - end >= 400:
            result.append(stamp(end))
    lrc = "\n".join(result) + "\n"
    try:
        return lrc if len(parse_lrc(lrc)) == len(lines) else None
    except ValueError:
        return None
