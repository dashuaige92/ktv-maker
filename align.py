"""Upgrade line-timed LRC with local Japanese and Mandarin forced alignment."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from dataclasses import replace
from itertools import groupby
from statistics import median

from ktv import (RUBY, audio_duration, backing_masks, chinese_units, file_digest,
                 has_japanese, lead_lyric, lyric_units, parse_lrc)


def timestamp(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes:02}:{seconds:02}.{ms % 1000:03}"


def lyric_route(lyric):
    units = lyric_units(lyric)
    if not chinese_units(units):
        return "ja-en"
    if has_japanese(units):
        return "mixed_ja_zh"
    return "zh"


def timing_groups(lyric):
    """Use one sweep unit per Latin word and attach unsung punctuation."""
    groups = []
    leading = ""
    in_word = False
    for raw, visible in lyric_units(lyric):
        latin = bool(re.fullmatch(r"[A-Za-z0-9]+", visible))
        if latin and in_word:
            text, plain = groups[-1]
            groups[-1] = (text + raw, plain + visible)
        elif any(char.isalnum() for char in visible):
            groups.append((leading + raw, leading + visible))
            leading = ""
        elif groups:
            text, plain = groups[-1]
            groups[-1] = (text + raw, plain + visible)
        else:
            leading += raw
        in_word = latin or (in_word and visible in {"'", "’", "-"})
    return groups


def export_line(cue, lyric, line, upper_bound):
    prefix = f"[{timestamp(cue.start)}]"
    fallback = prefix + f"<{timestamp(cue.start)}>{lyric}<{timestamp(cue.end)}>"
    if line is None:
        return fallback, "unsupported_or_unavailable_route"
    if line.status != "ctc" or line.timing_source not in {"ctc", "ctc_rescaled"}:
        return fallback, "model_fallback"
    units = line.display_units
    plain = RUBY.sub(r"\1", lyric)
    if "".join(unit["text"] for unit in units) != plain:
        return fallback, "display_text_mismatch"
    if not units:
        return fallback, "empty_alignment"

    groups = timing_groups(lyric)
    parts = []
    index = 0
    previous = -10
    end = min(upper_bound, max(unit["end_ms"] for unit in units)) // 10 * 10
    for formatted, visible in groups:
        first_sung = next(offset for offset, char in enumerate(visible) if char.isalnum())
        unit_time = units[index + first_sung]["start_ms"] // 10 * 10
        index += len(visible)
        start = max(cue.start, unit_time, previous + 10)
        if start >= end or start - unit_time > 80:
            return fallback, "timing_conflict"
        parts.append(f"<{timestamp(start)}>{formatted}")
        previous = start
    if not parts:
        return fallback, "empty_alignment"
    return prefix + "".join(parts) + f"<{timestamp(end)}>", "enhanced"


def restore_backing(cue, lyric, backing, enhanced, window_end):
    """Reinsert visible backing text without consuming lead syllable timing."""
    units = lyric_units(lyric)
    if not backing:
        return enhanced
    lead = [index for index in range(len(units)) if index not in backing and units[index][1].strip()]
    backing = backing | set(range(lead[0])) | set(range(lead[-1] + 1, len(units)))
    line = parse_lrc(enhanced)[0]
    lead_segments = []
    for index, (start, end, text) in enumerate(line.segments):
        letters = lyric_units(text)
        lead_segments.extend((index, start + (end - start) * j // len(letters))
                             for j in range(len(letters)))
    if len(lead_segments) != len(units) - len(backing):
        return None
    end = max(cue.end, line.end)
    lead_index = 0
    positioned = []
    for silent, group in groupby(enumerate(units), key=lambda item: item[0] in backing):
        run = [raw for _, (raw, _) in group]
        if silent:
            if not lead_index:
                start = cue.start
            elif lead_index == len(lead_segments):
                start = line.end
                end = min(window_end, max(end, start + 10))
                start = min(start, end - 10)
            else:
                start = lead_segments[lead_index][1] - 10
            positioned.append((start, "".join(run)))
        else:
            for _, part in groupby(zip(lead_segments[lead_index:lead_index + len(run)], run),
                                   key=lambda item: item[0][0]):
                group_units = list(part)
                positioned.append((group_units[0][0][1], "".join(raw for _, raw in group_units)))
            lead_index += len(run)
    parts = [f"[{timestamp(cue.start)}]"]
    previous = cue.start - 10
    for start, text in positioned:
        start = max(previous + 10, start // 10 * 10)
        if start >= end // 10 * 10:
            return None
        parts.append(f"<{timestamp(start)}>{text}")
        previous = start
    return "".join(parts) + f"<{timestamp(end)}>"


def write_if_changed(path, data):
    if path.is_file() and path.read_bytes() == data:
        return
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_bytes(data)
    pending.replace(path)


def compressed_tail(segments):
    """Detect a cluster of very short highlight steps at the end of a line."""
    tail = segments[-6:]
    return len(tail) == 6 and sum(end - start <= 100 for start, end, _ in tail) >= 5


def sweep_anomalies(cues, report):
    """Return review candidates for unusual lead timing after repair."""
    parts = [[lyric_units(text) for _, _, text in cue.segments] for cue in cues]
    masks = backing_masks([[unit for segment in row for unit in segment] for row in parts])
    lead = []
    for cue, row, mask, info in zip(cues, parts, masks, report):
        spans = []
        offset = 0
        if info["status"] == "enhanced":
            for (start, end, _), units in zip(cue.segments, row):
                indices = range(offset, offset + len(units))
                letters = sum(char.isalnum() for _, visible in units for char in visible)
                if letters and mask.isdisjoint(indices):
                    spans.append((start, end, (end - start) / letters))
                offset += len(units)
        lead.append(spans)

    for index, (spans, info) in enumerate(zip(lead, report)):
        info["sweep_flags"] = []
        nearby = [pace for row in lead[max(0, index - 2):index + 3] for _, _, pace in row]
        if len(spans) < 4 or len(nearby) < 10:
            continue
        typical = median(nearby)
        for start, end, pace in spans:
            if end - start >= 1800 and pace >= 6 * typical:
                info["sweep_flags"].append({"kind": "stretched", "start_ms": start, "end_ms": end})
        short = []
        line_pace = median(pace for _, _, pace in spans)
        limit = min(100, 0.55 * typical, 0.60 * line_pace)
        runs = []
        for start, end, pace in spans:
            if end - start > limit or (short and short[-1][1] != start):
                if len(short) >= 5:
                    runs.append(short)
                short = []
            if end - start <= limit:
                short.append((start, end))
        if len(short) >= 5:
            runs.append(short)
        for run in runs:
            if run[0][0] == spans[0][0] or run[-1][1] == spans[-1][1]:
                info["sweep_flags"].append({"kind": "squeezed", "start_ms": run[0][0], "end_ms": run[-1][1]})


def retry_blank_markers(vocals, checkpoint, directory, device, route, cues, original,
                        timeline, indices, aligned, audio_end_ms):
    windows = []
    for index in indices:
        cue = cues[index]
        next_start = cues[index + 1].start if index + 1 < len(cues) else audio_end_ms
        if next_start - cue.end < 350:
            continue
        output, status = export_line(cue, original[index], aligned.get(index), cue.end)
        if status == "enhanced":
            rendered = parse_lrc(output)[0]
            if cue.end - rendered.end <= 80 and compressed_tail(rendered.segments):
                windows.append((index, next_start))
    if not windows:
        return {}

    print(f"Retrying {len(windows)} compressed line(s) past blank LRC markers.", flush=True)
    retry_directory = directory / "blank-marker-retry"
    retry_directory.mkdir(exist_ok=True)
    try:
        lines = run_alignment(vocals, checkpoint, retry_directory, device,
                              [dict(timeline[index], end_ms=end) for index, end in windows], route)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Blank-marker retry could not complete: {error}", flush=True)
        return {}

    repaired = {}
    for line in lines:
        index, end = windows[line.source_index]
        cue = cues[index]
        expanded = replace(cue, end=end)
        output, status = export_line(expanded, original[index], line, end)
        if status != "enhanced":
            continue
        rendered = parse_lrc(output)[0]
        if rendered.end > cue.end + 100 and not compressed_tail(rendered.segments):
            aligned[index] = line
            repaired[index] = expanded
    return repaired


def align(vocals, lyrics, model, work_dir, device, chinese_model=None):
    import torch
    from filelock import FileLock

    if device == "cpu":
        from lyric_timing import cpu_threads
        torch.set_num_threads(cpu_threads())
    if vocals.suffix.lower() not in {".flac", ".wav", ".mp3"}:
        raise ValueError("Use a FLAC, WAV, or MP3 lead-vocal stem")
    text = lyrics.read_text(encoding="utf-8-sig")
    audio_end_ms = round(audio_duration(vocals) * 1000)
    cues = parse_lrc(text, audio_end_ms=audio_end_ms)
    if any(len(cue.segments) != 1 for cue in cues):
        raise ValueError("Supply a line-level LRC")
    original = [cue.segments[0][2] for cue in cues]
    masks = backing_masks([lyric_units(lyric) for lyric in original])
    lead = [lead_lyric(lyric, backing).strip() for lyric, backing in zip(original, masks)]
    windows = list(cues)
    for index, (cue, following) in enumerate(zip(cues, cues[1:])):
        if lead[index] and not lead[index + 1] and cue.end == following.start:
            windows[index] = replace(cue, end=following.end)
    timeline = [{"start_ms": cue.start, "end_ms": cue.end,
                 "text": RUBY.sub(r"\1", lyric)}
                for cue, lyric in zip(windows, lead)]
    routes = [lyric_route(lyric) if lyric else "backing" for lyric in lead]
    multilingual = any(route not in {"ja-en", "backing"} for route in routes)
    version = b"ktv-align-v5"
    fingerprint = hashlib.sha256(version + file_digest(vocals) + text.encode("utf-8"))
    for item in sorted(model.iterdir()):
        if item.is_file() and item.suffix in {".json", ".safetensors"}:
            fingerprint.update(item.name.encode("utf-8") + file_digest(item))
    if multilingual and chinese_model:
        fingerprint.update(file_digest(chinese_model))

    directory = work_dir / fingerprint.hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(str(directory / "alignment.lock"), timeout=0):
        aligned = {}
        repaired = {}
        for route, checkpoint in (("ja-en", model), ("zh", chinese_model)):
            indices = [index for index, current in enumerate(routes) if current == route]
            if not indices or checkpoint is None:
                continue
            route_dir = directory / route if multilingual else directory
            route_dir.mkdir(exist_ok=True)
            lines = run_alignment(vocals, checkpoint, route_dir, device,
                                  [timeline[index] for index in indices], route)
            aligned.update((indices[line.source_index], line) for line in lines)
            repaired.update(retry_blank_markers(vocals, checkpoint, route_dir, device, route,
                                                windows, lead, timeline, indices, aligned, audio_end_ms))
        return export_alignment(directory, cues, original, lead, masks, windows, routes, aligned, repaired)


def run_alignment(vocals, model, directory, device, timeline, route):
    from lyric_align import AlignmentConfig, ModelPaths, prepare_song

    stems = directory / "stems"
    stems.mkdir(exist_ok=True)
    suffix = vocals.suffix.lower()
    for target in (directory / f"audio{suffix}", stems / f"vocals{suffix}"):
        if not target.is_file():
            try:
                os.link(vocals, target)
            except OSError:
                pending = target.with_suffix(".part")
                shutil.copyfile(vocals, pending)
                pending.replace(target)
    write_if_changed(directory / "metadata.json", b"{}\n")
    write_if_changed(directory / "lyrics_timeline.json",
                     json.dumps(timeline, ensure_ascii=False).encode("utf-8"))
    artifact = prepare_song(
        directory, stages=("reading", "ctc"),
        config=AlignmentConfig(
            models=ModelPaths(ctc_model_path=model), device=device, keep_vocals=True,
            vocals_format=suffix[1:], enable_offset=False, language=route,
        ),
        progress=lambda stage, fraction, message: print(
            f"{stage}: {fraction:.0%} {message}", flush=True
        ) if fraction in {0, 1} else None,
    )
    if artifact.stages["ctc"]["status"] != "done":
        detail = artifact.stages["ctc"].get("error", artifact.stages["ctc"]["status"])
        raise ValueError(f"Acoustic alignment did not complete: {detail}")
    return artifact.lines


def export_alignment(directory, cues, original, lead, masks, windows, routes, aligned, repaired):
    outputs = []
    report = []
    for index, (cue, lyric) in enumerate(zip(cues, original)):
        line = aligned.get(index)
        window = repaired.get(index, windows[index])
        enhanced, status = export_line(window, lead[index], line, window.end)
        if status == "enhanced":
            enhanced = restore_backing(cue, lyric, masks[index], enhanced, window.end)
        if not enhanced or status != "enhanced":
            enhanced, _ = export_line(cue, lyric, None, cue.end)
            if not lead[index]:
                status = "backing_only"
            elif status == "enhanced":
                status = "backing_timing_conflict"
        outputs.append(enhanced)
        report.append({"line": index + 1, "original_start_ms": cue.start, "status": status,
                       "route": routes[index], "timing_source": getattr(line, "timing_source", None),
                       "blank_marker_relaxed": index in repaired,
                       "ctc_score": getattr(line, "ctc_score", None),
                       "warnings": getattr(line, "warnings", [])})
    payload = "\n".join(outputs) + "\n"
    roundtrip = parse_lrc(payload)
    if ["".join(segment[2] for segment in cue.segments) for cue in roundtrip] != original:
        raise ValueError("Enhanced output changed the display lyrics")
    sweep_anomalies(roundtrip, report)

    output = directory / "enhanced.lrc"
    write_if_changed(output, payload.encode("utf-8"))
    write_if_changed(directory / "timing-report.json",
                     (json.dumps(report, indent=2) + "\n").encode("utf-8"))
    count = sum(item["status"] == "enhanced" for item in report)
    backing = sum(item["status"] == "backing_only" for item in report)
    print(f"Enhanced {count}/{len(cues) - backing} lead lines. "
          f"{backing} backing-only lines retain their display cues.")
    return output


def main():
    from gpu_inference import install_ctc
    install_ctc()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mix", type=Path, help="Original full recording for suspect lead windows")
    parser.add_argument("--vocals", type=Path, required=True)
    parser.add_argument("--lyrics", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True, help="Local NextFire checkpoint directory")
    parser.add_argument("--chinese-model", type=Path, help="Local MMS_FA model.pt checkpoint")
    parser.add_argument("--work-dir", type=Path, default=Path("work/alignment"))
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = parser.parse_args()
    try:
        vocals = args.vocals.resolve(strict=True)
        model = args.model.resolve(strict=True)
        chinese = args.chinese_model.resolve(strict=True) if args.chinese_model else None
        result = align(vocals, args.lyrics.resolve(strict=True), model, args.work_dir.resolve(),
                       args.device, chinese)
        if args.mix:
            from hybrid import hybrid
            try:
                candidate = hybrid(result, args.lyrics, vocals, args.mix, model, chinese, args.device)
                report = json.loads(candidate.with_name("timing-report.json").read_text(encoding="utf8"))
                count = sum(r.get("hybrid", "").startswith("mix_") for r in report)
                print(f"Hybrid alignment: {count} lines recovered from the original mix.")
                result = candidate
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"Keeping lead alignment after mix retry: {error}")
        print(result)
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Alignment failed: {error}\n")


if __name__ == "__main__":
    main()
