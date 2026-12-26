"""Compare adjacent CTC hypotheses on the same local vocal frames."""
from difflib import SequenceMatcher
import json
from pathlib import Path
import re

from ktv import lead_lyric, parse_lrc
from lyric_repeats import VocalMatch


def similarity(a, b):
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def windows(flags, duration):
    spans = []
    for f in sorted(flags, key=lambda row: row["start_ms"]):
        if f["kind"] != "stretched":
            continue
        lo, hi = max(0, f["start_ms"] - 11000), min(duration, f["start_ms"] + 6500)
        if spans and hi - spans[-1][0] <= 25000:
            spans[-1] = (spans[-1][0], hi)
        elif len(spans) < 6:
            spans.append((lo, hi))
    return spans


def choose(cues, targets, flags, audio, infer, vocab, blank, span, debug=False):
    from lyric_align.stages import _forced_align
    lo, hi = span
    probs = infer(audio[lo*16:hi*16])
    scale = (hi-lo) / len(probs)
    inverse = {n: c for c, n in vocab.items()}
    decoded = probs.argmax(-1).tolist()
    peaks = [(i, inverse[t]) for i, t in enumerate(decoded) if t != blank and
             (not i or t != decoded[i-1]) and re.fullmatch("[a-z]", inverse[t])]
    found = []
    for index, cue in enumerate(cues):
        if not lo <= cue.start < hi:
            continue
        for size in (2, 1):
            after = index + size
            lines = targets[index:after]
            if (after >= len(cues) or not all(lines) or lines == targets[after:after+size]
                    or any(not lead_lyric(c.segments[0][2]) for c in cues[index:after])):
                continue
            text = "".join(lines)
            if len(text) < 14 or len(text) > 96 or any(c not in vocab for c in text):
                continue
            start = max(0, round((cue.start-lo-150)/scale))
            # Include a possible second occurrence that overlaps the next line's bad anchor.
            end = min(hi, cues[after].start + 4700, cue.start + 14000)
            stop = round((end-lo)/scale)
            if stop-start < 2*len(text):
                continue
            tokens = [vocab[c] for c in text]
            segment = probs[start:stop]
            spans, twice = _forced_align(segment, tokens*2, blank)
            single = _forced_align(segment, tokens, blank)[1]
            gain = twice - single
            if gain < 0.15 or twice < -2.0:
                continue
            start2 = start + spans[len(text)][0]
            if not any(lo+start2*scale-900 <= f["start_ms"] <= end+800
                       for f in flags if f["kind"] == "stretched"):
                continue
            # Compare independently decoded sounds, excluding trailing unrelated lyrics.
            def heard(a, z):
                return "".join(c for i,c in peaks if a <= i < z)
            first = heard(start, start2)
            second = heard(start2, stop)
            if not first or not second:
                continue
            _, count = max((similarity(first, second[:n]), n)
                           for n in range(max(1, int(len(first)*.75)), int(len(first)*1.25)+2))
            available = [(i,c) for i,c in peaks if start2 <= i < stop]
            count = min(count, len(available))
            second = second[:count]
            finish = available[count-1][0]
            agreement = similarity(first, second)
            match = min(similarity(first, text), similarity(second, text))
            if debug:
                print(index, size, round(gain,2), round(twice,2), first, second, round(agreement,2),
                      round(match,2), round(lo+scale*start2), round(lo+scale*finish), flush=True)
            if (agreement < .76 or match < .54 or len(first) < .6*len(text)
                    or not .65 <= (finish-start2)/(start2-start) <= 1.4):
                continue
            # Use the repeated vocal onset and the relative positions of the existing cues.
            onset = round(lo+scale*start2)
            length = onset-cue.start
            last = round(lo+scale*finish)+160
            if last < cues[after].start-250 or last > end+300 or length < 950*size:
                continue
            if size == 2 and not 0.25 < (cues[index+1].start-cue.start)/length < .75:
                continue
            groups = []
            for shift, until in ((0, onset), (length, last)):
                group = []
                for i in range(index, after):
                    left = cues[i].start + shift
                    right = cues[i+1].start + shift if i+1 < after else until
                    group.append(VocalMatch(left, right, targets[i], agreement))
                groups.append(group)
            found.append((agreement+match+gain, (after-1,index,*groups)))
    return found


def propose(source, folder, flags, vocals, model, duration, debug=False):
    import torch
    from lyric_align import AlignmentConfig, ModelPaths
    from lyric_align.stages import _ctc_inference, _decode_audio
    from lyric_timing import cpu_threads

    torch.set_num_threads(cpu_threads())
    cues = parse_lrc(source, audio_end_ms=duration)
    if folder.name.startswith("hybrid-"):
        folder = folder.parent
    if (folder / "ja-en/alignment.json").is_file():
        folder = folder / "ja-en"
    doc = json.loads((folder / "alignment.json").read_text(encoding="utf-8"))
    by_start = {line["start_ms"]: (line.get("ctc_window") or {}).get("target", "")
                for line in doc["lines"]}
    targets = [by_start.get(cue.start, "") for cue in cues]
    cfg = AlignmentConfig(models=ModelPaths(ctc_model_path=Path(model).resolve()),
                          device="cpu", language="ja-en")
    infer, vocab, blank = _ctc_inference(cfg)
    audio = _decode_audio(Path(vocals), "ffmpeg", 16000)
    found = []
    with torch.inference_mode():
        for span in windows(flags, duration):
            found.extend(choose(cues, targets, flags, audio, infer, vocab, blank, span, debug))
    accepted = []
    for _, candidate in sorted(found, key=lambda pair: pair[0], reverse=True):
        right, index, first, second = candidate
        if any(first[0].start < x[3][-1].end and second[-1].end > x[2][0].start for x in accepted):
            continue
        accepted.append(candidate)
    return cues, sorted(accepted, key=lambda x: x[0])


def confirm_borderline(source, cues, proposals, flags, duration, vocals, small):
    """A second opinion may veto marginal acoustic matches, never add its own."""
    from lyric_repeats import find_repeats
    from lyric_timing import cpu_threads
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio
    from ktv import KANA

    voice = decode_audio(str(vocals), sampling_rate=16000)
    from gpu_inference import remote
    engine = None
    confirmed = []
    for candidate in proposals:
        right, index, first, second = candidate
        if first[0].score >= .83:
            confirmed.append(candidate)
            continue
        left = max(0, first[0].start-500)
        stop = min(duration, second[-1].end+500)
        samples = voice[left*16:stop*16]
        language = "ja" if KANA.search(source) else None
        words = remote("base-ja" if language else "base-auto", samples)
        if words is None:
            if engine is None:
                engine = WhisperModel(str(small), device="cpu", compute_type="int8", cpu_threads=cpu_threads())
            segments, _ = engine.transcribe(samples, word_timestamps=True, language=language,
                                             beam_size=1, condition_on_previous_text=False)
            words = [(w.start, w.end, w.word) for segment in segments for w in segment.words or []]
        words = [(a+left/1000, b+left/1000, word) for a, b, word in words]
        _, matches = find_repeats(source, words, flags, duration)
        if any(r == right and i == index and abs(b[0].start-second[0].start) < 600
               for r, i, _, b in matches):
            confirmed.append(candidate)
    return confirmed


def main():
    from gpu_inference import install_ctc
    install_ctc()
    import sys
    from lyric_repeats import repeat_draft
    lyric, enhanced, vocals, model, small = map(Path, sys.argv[1:6])
    duration = int(sys.argv[6])
    source = lyric.read_text(encoding="utf-8-sig")
    report = json.loads(enhanced.with_name("timing-report.json").read_text(encoding="utf-8"))
    flags = [f for row in report for f in row.get("sweep_flags", [])]
    cues, matches = propose(source, enhanced.parent, flags, vocals, model, duration)
    if any(item[2][0].score < .83 for item in matches):
        if (small / "model.bin").is_file():
            matches = confirm_borderline(source, cues, matches, flags, duration, vocals, small)
        else:
            matches = [item for item in matches if item[2][0].score >= .83]
    print(json.dumps(repeat_draft(cues, matches, enhanced.read_text(encoding="utf-8"), duration)))


if __name__ == "__main__":
    main()
