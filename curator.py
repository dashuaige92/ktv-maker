"""PC-only curator. All network access is confined to the supplied music client."""
import argparse
from collections import Counter
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sys
import time

from discovery import ROOT, TARGET, VIDEO, context, encode, insert_candidate, normalize, open_catalogue

ALTERNATE = re.compile(
    r"\b(instrumental|karaoke|live|short|remix|cover|off vocal|tv size|sped up|slowed)\b"
    r"|カラオケ|歌ってみた|オフボーカル|ライブ音源|ショート(?:版|ver)|youtube[ -]*(?:edit|ver)|ティザー|teaser|preview|ダイジェスト|remastered|tv[ -]*(?:ver|サイズ)", re.I)


def validate(leads):
    if not isinstance(leads, list) or not 1 <= len(leads) <= 20:
        raise ValueError("Provide 1–20 research leads")
    for lead in leads:
        if (not isinstance(lead, dict)
                or set(lead) - {"category", "artist", "title", "score"}
                or not isinstance(lead.get("category"), str) or lead["category"] not in TARGET
                or type(lead.get("score")) is not int or not 0 <= lead["score"] <= 100):
            raise ValueError("Invalid lead category, fields or score")
        for key in ("artist", "title"):
            if key == "title" and key not in lead:
                continue
            value = lead.get(key)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 180:
                raise ValueError("Invalid " + key)


def matches(hit, lead):
    title = hit.get("title")
    return (isinstance(title, str) and 1 <= len(title.strip()) <= 180
            and not ALTERNATE.search(normalize(title))
            and normalize(title) == normalize(lead.get("title", title))
            and any(normalize(a.get("name") or "") == normalize(lead["artist"])
                    for a in hit.get("artists") or []))


def song_key(artist, title):
    """Compare common official video labels without collapsing distinct versions."""
    label = normalize(title)
    credit = normalize(artist)
    if label.startswith(credit):
        tail = label[len(credit):].strip()
        if tail.startswith(("-", "–", "—", "/", "|", "「", "『", '"')):
            label = tail.lstrip("-–—/| ")
    quoted = re.match(r'^[「『"]([^」』"]+)[」』"](.*)$', label)
    video_label = r"(?:official\s*)?(?:music\s*(?:video|clip)|mv|video)"
    if quoted and (not quoted[2] or re.search(video_label, quoted[2]) or '主題歌' in quoted[2]):
        label = quoted[1]
    label = re.sub(r"[\s(【\[–—-]+" + video_label + r"[)】\]]*(?: */ .*)?$", "", label)
    return label.strip()


def variant_exists(db, artist, title, video):
    key = song_key(artist, title)
    rows = db.execute("SELECT video,title FROM recordings WHERE artist=? COLLATE NOCASE", (artist,))
    return any(other != video and song_key(artist, name) == key for other, name in rows)


def verify(response, video, artist, title):
    details = response.get("videoDetails") or {}
    if ((response.get("playabilityStatus") or {}).get("status") != "OK"
            or details.get("videoId") != video or details.get("isLiveContent")
            or details.get("musicVideoType") not in {"MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV"}
            or normalize(details.get("title") or "") != normalize(title)
            or normalize((details.get("author") or "").removesuffix(" - Topic")) != normalize(artist)):
        return None
    try:
        duration = int(details.get("lengthSeconds"))
        views = int(details.get("viewCount") or 0)
    except (TypeError, ValueError):
        return None
    if 100 <= duration <= 600 and 0 <= views < 2**63:
        return duration, views


def curate(db, leads, music, budget=60, refresh=False):
    validate(leads)
    if not 1 <= budget <= 100:
        raise ValueError("Choose 1–100 client calls")
    db.execute("""CREATE TABLE IF NOT EXISTS evidence(
        video TEXT PRIMARY KEY, checked INTEGER, seconds INTEGER, views INTEGER,
        curator_score INTEGER)""")
    counts = Counter(calls=0, added=0, updated=0)
    attempted = set()
    for lead in leads:
        if counts["calls"] >= budget:
            break
        artist = lead["artist"].strip()
        query = (artist + " " + lead.get("title", "")).strip()
        counts["calls"] += 1
        hits = music.search(query, filter="songs", limit=20, ignore_spelling=True)
        accepted = 0
        for hit in hits[:20]:
            if counts["calls"] >= budget or accepted >= 3:
                break
            video = hit.get("videoId")
            if not isinstance(video, str) or not VIDEO.fullmatch(video) or not matches(hit, lead):
                continue
            if video in attempted or db.execute("SELECT 1 FROM history WHERE video=?", (video,)).fetchone():
                counts["skipped"] += 1
                continue
            title = hit["title"].strip()
            identity = json.dumps([normalize(artist), normalize(title)])
            old = db.execute("SELECT * FROM recordings WHERE video=? OR identity=?",
                             (video, identity)).fetchall()
            if old and not (refresh and len(old) == 1 and old[0]["video"] == video
                            and old[0]["identity"] == identity):
                counts["skipped"] += 1
                continue
            if variant_exists(db, artist, title, video):
                counts["skipped"] += 1
                continue
            attempted.add(video)
            counts["calls"] += 1
            facts = verify(music.get_song(video), video, artist, title)
            if facts is None:
                counts["rejected"] += 1
                continue
            seconds, views = facts
            score = round(.8 * lead["score"] + min(20, 2.5 * math.log10(1 + views)))
            row = dict(artist=artist, title=title, category=lead["category"], score=score,
                       url="https://www.youtube.com/watch?v=" + video)
            with db:
                insert_candidate(db, row)
                db.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?,?,?)",
                           (video, int(time.time()), seconds, views, lead["score"]))
            counts["updated" if old else "added"] += 1
            accepted += 1
    return dict(counts=counts, needed=json.loads(context(db))["needed"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("leads", type=Path)
    parser.add_argument("--budget", type=int, default=60)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    leads = json.loads(args.leads.read_text(encoding="utf-8-sig"))
    validate(leads)
    from ytmusicapi import YTMusic
    ROOT.mkdir(exist_ok=True)
    with closing(open_catalogue(ROOT / "discovery.sqlite3")) as db:
        report = curate(db, leads, YTMusic(language="ja", location="JP"), args.budget, args.refresh)
        sys.stdout.buffer.write(encode(report))


if __name__ == "__main__":
    main()
