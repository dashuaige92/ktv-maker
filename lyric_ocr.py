"""Build a reviewable line-timed LRC from a video's onscreen lyric region."""

import argparse
from collections import Counter
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import unicodedata

from ktv import parse_lrc


DEFAULT_REGION = (0.10, 0.77, 0.94, 0.94)
SAMPLE_INTERVAL = 0.5


def text_key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalpha())


def scan(video, region):
    try:
        import cv2
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as error:
        raise ValueError("Install rapidocr-onnxruntime to enable lyric OCR") from error

    cv2.setNumThreads(1)
    engine = RapidOCR(intra_op_num_threads=3, inter_op_num_threads=1, det_limit_type="max",
                      det_limit_side_len=736, text_score=0.60)
    capture = cv2.VideoCapture(str(video))
    fps = capture.get(cv2.CAP_PROP_FPS)
    if not capture.isOpened() or not fps:
        capture.release()
        raise ValueError("Cannot read the source video for lyric OCR")
    step = max(1, round(fps * SAMPLE_INTERVAL))
    left, top, right, bottom = region
    frame_index = 0
    try:
        while capture.grab():
            if frame_index % step == 0:
                ok, image = capture.retrieve()
                if not ok:
                    raise ValueError("Cannot decode a source frame for lyric OCR")
                height, width = image.shape[:2]
                crop = image[round(height * top):round(height * bottom),
                             round(width * left):round(width * right)]
                if min(crop.shape[:2]) < 16:
                    raise ValueError("The selected OCR region is too small")
                if crop.shape[1] > 736:
                    crop = cv2.resize(crop, (736, round(crop.shape[0] * 736 / crop.shape[1])),
                                      interpolation=cv2.INTER_AREA)
                # Dark-mode fades sometimes show an identical caption on successive frames.
                if frame_index and crop.shape == previous.shape and np.mean(
                        cv2.absdiff(crop, previous)) < 0.65:
                    candidates = previous_candidates
                else:
                    boxes, _ = engine(crop, use_cls=False)
                    candidates = []
                    for box, text, confidence in boxes or []:
                        text = re.sub(r"[<>{}\\｜《》\[\]]", "", text).strip()
                        if len(text_key(text)) >= 3 or text.strip("：:· ") in {"男", "女", "合"}:
                            candidates.append((float(sum(point[1] for point in box) / 4),
                                               float(sum(point[0] for point in box) / 4),
                                               text, float(confidence)))
                    candidates.sort()
                previous, previous_candidates = crop, candidates
                yield frame_index / fps, candidates
            frame_index += 1
    finally:
        capture.release()


def caption_text(candidates):
    if not candidates:
        return "", 0.0
    # Prefer the row with the most recognized text over corner watermarks.
    rows = [[item for item in candidates if abs(center - item[0]) <= 10]
            for center, _, _, _ in candidates]
    row = max(rows, key=lambda items: sum(len(text_key(item[2])) for item in items))
    row.sort(key=lambda item: item[1])
    return " ".join(item[2] for item in row), min(item[3] for item in row)


def caption_runs(samples):
    run = []
    for time, candidates in samples:
        text, score = caption_text(candidates)
        key = text_key(text)
        if run and (not key or SequenceMatcher(None, run[0][2], key).ratio() < 0.83):
            yield run
            run = []
        if key:
            run.append((time, text, key, score))
    if run:
        yield run


def draft_lrc(samples):
    lines = []
    for group in caption_runs(samples):
        start, end = group[0][0], group[-1][0] + SAMPLE_INTERVAL
        if len(group) < 2 or end - start > 24:
            continue
        counts = Counter(item[2] for item in group)
        key = counts.most_common(1)[0][0]
        _, text, _, confidence = max((item for item in group if item[2] == key), key=lambda item: item[3])
        if re.match(r"^(?:演唱|作词|作詞|作曲|编曲|編曲|视频|視[頻频]|影片|字幕|歌词|歌詞|制作|製作|composer|lyrics by).*?[:：]", text, re.I):
            continue
        lines.append({"start": round(start, 2), "end": round(end, 2), "text": text,
                      "confidence": round(confidence, 3), "samples": len(group)})

    def stamp(seconds):
        minutes, hundredths = divmod(round(seconds * 100), 6000)
        return f"[{minutes:02d}:{hundredths / 100:05.2f}]"

    output = []
    for index, line in enumerate(lines):
        output.append(stamp(line["start"]) + line["text"])
        if index + 1 == len(lines) or lines[index + 1]["start"] - line["end"] > 1.2:
            output.append(stamp(line["end"]))
    return "\n".join(output) + "\n", lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--region", type=float, nargs=4, default=DEFAULT_REGION,
                        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    args = parser.parse_args()
    left, top, right, bottom = args.region
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        parser.error("OCR region coordinates must be ordered fractions from 0 to 1")
    try:
        text, lines = draft_lrc(scan(args.video, args.region))
        if len(lines) >= 3:
            parse_lrc(text)
            pending = args.directory / "ocr-draft.tmp"
            pending.write_text(text, encoding="utf-8")
            pending.replace(args.directory / "ocr-draft.lrc")
        report = args.directory / "ocr-report.json"
        pending = report.with_suffix(".tmp")
        pending.write_text(json.dumps({"status": "draft_ready" if len(lines) >= 3 else "no_draft",
                                       "region": args.region, "cues": lines}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
        pending.replace(report)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Lyric OCR failed: {error}\n")


if __name__ == "__main__":
    main()
