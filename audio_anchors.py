"""Align published Latin lyrics with soft Whisper anchors and a whole-song MMS path."""

import re
import unicodedata
from ktv import parse_lrc


def norm(w):
    return re.sub(
        "[^a-z]",
        "",
        unicodedata.normalize(
            "NFKD", w.lower().translate(str.maketrans("аеорсху", "aeopcxy"))
        ),
    )


def match(x, y):
    # Globally maximize matched adjacent word pairs so repeated refrains cannot displace a verse.
    a = list(zip(x, x[1:]))
    b = list(zip(y, y[1:]))
    dp = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, u in enumerate(a, 1):
        for j, w in enumerate(b, 1):
            dp[i][j] = (
                dp[i - 1][j - 1] + 1 if u == w else max(dp[i - 1][j], dp[i][j - 1])
            )
    i, j = len(a), len(b)
    hits = []
    while i and j:
        if a[i - 1] == b[j - 1]:
            hits.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    pairs = {}
    last = -1
    for i, j in reversed(hits):
        for k in range(2):
            if i + k not in pairs and j + k > last:
                pairs[i + k] = last = j + k
    return pairs


def ts(t):
    return f"{t // 60000:02}:{t % 60000 / 1000:06.3f}"


def align(p, words, anchors, v):
    import numpy as np

    # Blank states alternate with letters. Adjacent identical letters require a blank.
    ids = [v[c] for _, _, t in words for c in t]
    z = np.zeros(len(ids) * 2 + 1, int)
    z[1::2] = ids
    skip = (z != 0) & (z != np.roll(z, 2))
    score = np.full(len(z), -np.inf, "f")
    score[0] = 0
    back = np.empty((len(p), len(z)), np.uint8)
    offsets = np.cumsum([0] + [len(t) for _, _, t in words])
    aidx = np.array(sorted(anchors), int)
    points = offsets[aidx]
    targets = np.array([anchors[k] for k in aidx], "f")
    if len(points):
        ix = np.arange(len(ids))
        expected = np.interp(ix, points, targets).astype("f")
        # Leave instrumental gaps between lines instead of stretching syllables across them.
        for h in np.flatnonzero(np.diff(targets) > 20):
            left, right = aidx[h : h + 2]
            if words[right][0] != words[left][0] + 1:
                continue
            split = next(
                k for k in range(left + 1, right + 1) if words[k][0] == words[right][0]
            )
            a, b, c = offsets[[left, split, right]]
            expected[a:b] = targets[h] + 0.1 * np.arange(b - a)
            expected[b:c] = targets[h + 1] - 0.1 * np.arange(c - b, 0, -1)

        distance = np.minimum(
            ix - np.maximum.accumulate(np.where(np.isin(ix, points), ix, -9999)),
            np.minimum.accumulate(np.where(np.isin(ix, points), ix, 999999)[::-1])[::-1]
            - ix,
        )
        weight = (1 / (0.31 + distance * 0.13) ** 2).astype("f")
    else:
        expected = weight = 0
    for i, row in enumerate(p):
        a = np.roll(score, 1)
        a[0] = -np.inf
        b = np.where(skip, np.roll(score, 2), -np.inf)
        m = np.maximum(score, a)
        back[i] = np.where(b > m, 2, a > score)
        score = np.maximum(m, b) + row[z]
        score[1::2] -= weight * (i * 0.02 - expected) ** 2
    if not np.isfinite(score[-2:]).any():
        raise ValueError("No complete acoustic path")
    j = len(z) - 1 - int(score[-2] > score[-1])
    path = []
    for i in reversed(range(len(p))):
        path.append(j)
        j -= int(back[i, j])
    path = np.array(path[::-1])
    start = np.searchsorted(path, offsets[:-1] * 2 + 1) * 20 + 10
    end = np.searchsorted(path, offsets[1:] * 2) * 20 + 10
    return [(i, w, int(a), int(b)) for (i, w, t), a, b in zip(words, start, end)]


def emissions(track, model_path, threads):
    import torch
    from lyric_align.stages import _decode_audio, _load_mms_fa
    from lyric_align.exceptions import StageUnavailableError

    torch.set_num_threads(threads)
    try:
        model, vocab, rate = _load_mms_fa(model_path, "cpu")
    except StageUnavailableError as error:
        raise RuntimeError(str(error)) from error
    audio = torch.from_numpy(_decode_audio(track, "ffmpeg", rate).copy())
    frames = []
    with torch.inference_mode():
        for start in range(0, len(audio), rate * 20):
            left = max(0, start - rate * 3)
            if len(audio) - left < 400:
                break
            scores = model(audio[left : start + rate * 23][None])[0][0]
            offset = (start - left) // 320
            frames.append(scores[offset : offset + 1000])
    if not frames:
        raise ValueError("Empty recording")
    return torch.cat(frames).numpy(), vocab


def tokenize(lines):
    words = []
    for i, line in enumerate(lines):
        prefix = ""
        for word in re.findall(r"\S+\s*", line):
            token = norm(word)
            if any(c.isalpha() and not norm(c) for c in word) or any(
                c in word for c in "<>{}"
            ):
                return []
            if token:
                words.append((i, prefix + word, token))
                prefix = ""
            elif any(c.isalnum() for c in word):
                return []
            elif words and words[-1][0] == i:
                _, prev, t = words[-1]
                words[-1] = (i, prev + word, t)
            else:
                prefix += word
        if not words or words[-1][0] != i:
            return []
    return words


def enhanced(data, duration):
    output = []
    for k, (i, word, start, end) in enumerate(data):
        if not k or i != data[k - 1][0]:
            output.append("[" + ts(start) + "]")
        output.append("<" + ts(start) + ">" + word)
        if k + 1 == len(data) or data[k + 1][0] != i:
            bound = data[k + 1][2] if k + 1 < len(data) else round(duration * 1000)
            stop = min(bound, max(end + 100, start + 180))
            output.append("<" + ts(stop) + ">\n")
        elif data[k + 1][2] - start > 5000:
            return None
    result = "".join(output)
    parse_lrc(result, audio_end_ms=round(duration * 1000))
    return result


def refine(lines, transcript, duration, track, model_path, threads):
    """Require support across the song and reserve alternating words for timing checks."""
    words = tokenize(lines)
    heard = [(norm(w), t) for t, _, w in transcript if norm(w)]
    if not 24 <= len(words) <= 1800 or not 24 <= len(heard) <= 2400:
        return None
    if sum(len(w[2]) for w in words) * duration * 100 > 220_000_000:
        return None
    pairs = match([w[2] for w in words], [w for w, t in heard])
    if len(pairs) < 0.65 * max(len(words), len(heard)):
        return None
    supported = {words[i][0] for i in pairs}
    if len(supported) < 0.8 * len(lines) or any(
        right - left > 15 for left, right in zip([-1, *pairs], [*pairs, len(words)])
    ):
        return None
    anchors = {i: heard[j][1] for i, j in pairs.items() if i % 2 == 0}
    checks = {i: heard[j][1] for i, j in pairs.items() if i % 2}
    if min(len(anchors), len(checks)) < 10:
        return None
    import numpy as np

    scores, vocab = emissions(track, model_path, threads)
    data = align(scores, words, anchors, vocab)
    errors = [abs(data[i][2] - 1000 * t) for i, t in checks.items()]
    median, p90 = np.percentile(errors, [50, 90])
    print(
        f"Audio anchors: {len(anchors)} guides, {len(checks)} checks, median {median:.0f} ms, p90 {p90:.0f} ms.",
        flush=True,
    )
    if not (median <= 200 and p90 <= 500):
        return None
    return enhanced(data, duration)
