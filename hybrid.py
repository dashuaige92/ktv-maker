"""Check suspect lead timings against local audio, without changing the lyric text."""
from collections import defaultdict
from pathlib import Path
import json
import re
import hashlib
import subprocess
import tempfile

from align import (export_line, lead_lyric, restore_backing, timing_groups, timestamp,
                   run_alignment, sweep_anomalies, write_if_changed)
from ktv import backing_masks, lyric_units, parse_lrc, RUBY, file_digest


def suspect(cue, spans, status, weak, short, backing):
    if status == "backing_only":
        return False
    if weak or status != "enhanced":
        return True
    lengths = [b-a for a, b, _ in spans]
    imbalance = len(lengths) >= 2 and min(lengths) <= 100 and max(lengths) >= 1200
    long_tail = cue.end-cue.start >= 1800 and max(lengths) >= 1600
    return short and (imbalance or long_tail or (backing and max(lengths) >= 1200) or spans[0][0]-cue.start > 800)


def energy(audio, cue):
    import numpy as np
    samples = audio[cue.start*16:cue.end*16]
    return float(np.mean(samples**2)) if len(samples) else 0.


def word_candidate(probs, vocab, blank, words, frame_ms):
    """Use supported CTC labels, ignoring low-probability forced trailing letters."""
    from lyric_align.stages import _forced_align
    target = "".join(words)
    if not target or any(c not in vocab for c in target) or len(probs) < len(target)*2:
        return None
    ids = [vocab[c] for c in target]
    spans, _ = _forced_align(probs, ids, blank)
    supported = []
    for index, ((a, b), label) in enumerate(zip(spans, ids)):
        if b <= a:
            continue
        frames = (probs[a:b, label] >= -2.5).nonzero().flatten().tolist()
        if frames:
            supported.append((index, (a+frames[0])*frame_ms, (a+frames[-1]+1)*frame_ms))
    if len(supported) < max(2, len(ids)*.35):
        return None
    starts = []
    offset = 0
    for word in words:
        hits = [(a,b) for i,a,b in supported if offset <= i < offset+len(word)]
        if not hits:
            return None
        starts.append(hits[0][0])
        offset += len(word)
    # A forced final letter can latch onto a much later backing response.
    # Find the last uninterrupted run of audible labels in the final word,
    # retaining sustained vowels even if they span many seconds.
    peaks = (probs.argmax(-1) != blank).nonzero().flatten().tolist()
    end = starts[-1]
    for frame in peaks:
        t = frame * frame_ms
        if t < starts[-1]:
            continue
        if t-end > 350 or t > supported[-1][2]+100:
            break
        end = t+frame_ms
    if end <= starts[-1]:
        return None
    end += 80
    times = [round(t/10)*10 for t in starts+[end]]
    if any(b-a < 70 for a,b in zip(times,times[1:])):
        return None
    return times, len(supported)/len(ids)


def match_shift(audio, ref, cue, times):
    """Only transfer rhythm for strongly correlated audio at nearby offsets."""
    import numpy as np
    if ref.start == cue.start:
        return None
    a, b = times[0], times[-1]
    if b-a < 350 or b-a > 4500:
        return None
    b = min(b, a+700)  # Match the attack rather than later backing responses.
    start = max(cue.start+a-350, 0)
    x = audio[(ref.start+a)*16:(ref.start+b)*16:4]
    y = audio[start*16:(cue.start+b+350)*16:4]
    if len(x) == 0 or len(y) < len(x):
        return None
    power = np.cumsum(np.r_[0.,y.astype(float)**2])
    norm = np.sqrt((power[len(x):]-power[:-len(x)])*float(x@x))
    scores = np.correlate(y, x)/np.maximum(norm, 1e-9)
    best = int(scores.argmax())
    shift = round((start+best/4-cue.start-a)/10)*10
    if scores[best] < .21 or a+shift < -100 or cue.start+times[-1]+shift > cue.end:
        return None
    return float(scores[best]), [max(0,t+shift) for t in times]


def chant_windows(audio, requests, cues, model, device):
    import torch
    from lyric_align import AlignmentConfig, ModelPaths
    from lyric_align.stages import _ctc_inference
    cfg = AlignmentConfig(models=ModelPaths(ctc_model_path=model), device=device, language="ja-en")
    infer, vocab, blank = _ctc_inference(cfg)
    found = {}
    repeated = defaultdict(list)
    with torch.inference_mode():
        for i, words in requests.items():
            cue = cues[i]
            lo, hi = max(0,cue.start-300), min(len(audio)//16,cue.end+300)
            if hi-lo < 300:
                continue
            p = infer(audio[lo*16:hi*16])
            step = (hi-lo)/len(p)
            p = p[round((cue.start-lo)/step):round((cue.end-lo)/step)]
            candidate = word_candidate(p, vocab, blank, words, step)
            if candidate:
                times, confidence = candidate
                times[-1] = min(cue.end-cue.start, times[-1])
                if times[-1]-times[-2] < 70:
                    continue
                found[i] = (times, confidence, "mix_ctc")
                if confidence >= .6:
                    repeated[words].append(i)
    anchors = found.copy()
    for i, words in requests.items():
        matches = []
        for ref in repeated[words]:
            times, confidence, _ = anchors[ref]
            if confidence <= anchors.get(i, (None, 0))[1]:
                continue
            matched = match_shift(audio, cues[ref], cues[i], times)
            if matched:
                matches.append((matched[0], matched[1], confidence))
        if matches:
            _, times, confidence = max(matches)
            found[i] = times, confidence, "mix_repeat"
    return found


def hybrid(primary, source, vocals, mix, model, chinese_model, device):
    from filelock import FileLock
    key = hashlib.sha256(b"hybrid-v1" + file_digest(mix) + file_digest(primary)).hexdigest()
    folder = primary.parent / ("hybrid-" + key)
    folder.mkdir(exist_ok=True)
    output = folder / "enhanced.lrc"
    with FileLock(str(folder / "hybrid.lock"), timeout=0):
        if not output.is_file() or not (folder / "timing-report.json").is_file():
            refine(primary, source, vocals, mix, model, chinese_model, device, folder)
    return output


def refine(primary, source, vocals, mix, model, chinese_model, device, folder):
    import torch
    from lyric_align.stages import _decode_audio
    from lyric_timing import cpu_threads
    torch.set_num_threads(cpu_threads())
    lead_audio = _decode_audio(vocals, "ffmpeg", 16000)
    full = _decode_audio(mix, "ffmpeg", 16000)
    if abs(len(lead_audio)-len(full)) > 16000:
        raise ValueError("Original and lead stem have different durations")
    cues = parse_lrc(source.read_text(encoding="utf-8-sig"), audio_end_ms=round(len(lead_audio)/16))
    lyrics = [c.segments[0][2] for c in cues]
    masks = backing_masks([lyric_units(s) for s in lyrics])
    lead = [lead_lyric(s, m).strip() for s,m in zip(lyrics,masks)]
    report = json.loads(primary.with_name("timing-report.json").read_text(encoding="utf8"))
    rows = primary.read_text(encoding="utf8").splitlines()
    chants, other, weak = {}, defaultdict(list), {}
    for i,(cue, row, info) in enumerate(zip(cues, rows, report, strict=True)):
        if not lead[i] or info["blank_marker_relaxed"] or cue.end-cue.start < 200:
            continue
        spans = parse_lrc(row)[0].segments
        words = tuple(re.sub("[^a-z']", "", text.lower().replace("’", "'"))
                      for _,text in timing_groups(lead[i]))
        short = (1 <= len(words) <= 4 and all(words) and info["route"] == "ja-en"
                 and all(not c.isalnum() or (c.isascii() and c.isalpha()) for c in lead[i])
                 and cue.end-cue.start <= 15000)
        power = energy(full, cue)
        if power < 1e-7:
            continue
        weak[i] = energy(lead_audio, cue) < max(1e-6, power*.001)
        if not suspect(cue, spans, info["status"], weak[i], short, bool(masks[i])):
            continue
        info["hybrid"] = "kept_lead"
        if short:
            chants[i] = words
        elif info["route"] in ("ja-en", "zh"):
            other[info["route"]].append(i)

    def accept(i, candidate, method):
        cue = cues[i]
        restored = restore_backing(cue, lyrics[i], masks[i], candidate, cue.end)
        if not restored:
            return
        check = parse_lrc(restored)[0]
        if check.end > cue.end or "".join(s[2] for s in check.segments) != lyrics[i]:
            return
        rows[i] = restored
        report[i].update(hybrid=method, status="enhanced", timing_source=method)

    if chants:
        for i,(times, score, method) in chant_windows(full, chants, cues, model, device).items():
            cue = cues[i]
            old = parse_lrc(rows[i])[0].segments
            # Require a clear improvement before overriding a present lead.
            if not weak[i] and report[i]["status"] == "enhanced":
                if score < .55 or (old[-1][1]-cue.start-times[-1] < 450 and
                                   min(b-a for a,b,_ in old) >= 70):
                    continue
            parts = timing_groups(lead[i])
            line = f"[{timestamp(cue.start)}]" + "".join(
                f"<{timestamp(cue.start+t)}>{word}" for t,(word,_) in zip(times, parts))
            accept(i, line+f"<{timestamp(cue.start+times[-1])}>", method)
            report[i]["mix_support"] = round(score, 3)

    for route, indices in other.items():
        checkpoint = model if route == "ja-en" else chinese_model
        if checkpoint is None:
            continue
        path = folder / "mix.flac"
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=folder) as scratch:
                decoded = Path(scratch) / "mix.flac"
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(mix),
                                "-ar", "16000", "-ac", "1", str(decoded)], check=True, timeout=90)
                decoded.replace(path)
        timeline = [dict(start_ms=cues[i].start, end_ms=cues[i].end,
                         text=RUBY.sub(r"\1", lead[i])) for i in indices]
        lines = run_alignment(path, checkpoint, folder / route, device, timeline, route)
        for line in lines:
            i = indices[line.source_index]
            candidate, status = export_line(cues[i], lead[i], line, cues[i].end)
            if status == "enhanced" and line.ctc_score is not None and line.ctc_score > -1.5:
                accept(i, candidate, "mix_alignment")
    payload = "\n".join(rows)+"\n"
    sweep_anomalies(parse_lrc(payload), report)
    write_if_changed(folder/"timing-report.json", (json.dumps(report, indent=2)+"\n").encode())
    write_if_changed(folder/"enhanced.lrc", payload.encode())
