"""Publish an allowlisted song board. Never copy the internal dashboard or its JSON."""
import json
import re
import subprocess
import time
from pathlib import Path
from monitor import ID, read, ROOT
from upload import save_json

STAGES = {"Source & lyrics", "Source", "Lyrics", "Readings", "Vocal analysis", "Alignment",
          "Backing", "Vocal matching", "Repeat check", "Artwork", "Render", "Upload",
          "Lyric OCR", "Transcription"}
STATES = {"Failed", "Completed", "Queued", "Processing", "YouTube", "Rejected", "Deferred"}


LYRIC_ISSUES = {
    "we couldn't find reliable lyric timing": "Could not verify lyric timing.",
    "the lyric text we found did not match the vocals": "Published lyrics did not match the vocals closely enough.",
    "we couldn't find published lyrics or verified subtitles": "No published lyrics or verified subtitles found.",
}


def public_song(song):
    v = song["id"]
    status = song["status"]
    if not re.fullmatch(ID, v) or status not in STATES:
        return None
    item = dict(id=v, title=str(song.get("title") or v)[:160], status=status)
    for key in ("queued_at", "started_at", "finished_at", "uploaded_at"):
        stamp = song.get(key)
        if type(stamp) in (int, float) and 0 < stamp < 1e11:
            item[key] = int(stamp)
    if status == "Completed":
        link = re.fullmatch(r"https://(?:www\.youtube\.com/watch\?v=|youtu\.be/)("+ID+")",song.get("url") or "")
        if link:
            item["upload"] = link[1]
    runs = song.get("runs") or []
    if runs and status in {"Processing", "Failed", "Completed", "YouTube"}:
        run = runs[-1]
        times = {}
        for i,(stage,start) in enumerate(run["stages"]):
            if stage not in STAGES:
                continue
            end = run["stages"][i+1][1] if i+1<len(run["stages"]) else run.get("end")
            if end is not None:
                times[stage] = times.get(stage,0) + max(0, round(end-start))
            elif status == "Processing":
                item["stage"] = stage
        item["times"] = times
    if song.get("past") and status == "Completed":
        item["recovered"] = True
    if status == "Failed" and (issue := LYRIC_ISSUES.get(song.get("reason"))):
        item["issue"] = issue
    return item


def main():
    folder = Path.home() / "ktv-status"
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=folder, timeout=40, text=True).strip()
    data = read(ROOT / "dashboard.json")
    if abs(time.time()-data.get("at",0))>120:
        raise ValueError("Dashboard is stale")
    songs = [row for song in data["songs"] if (row:=public_song(song))]
    html = Path("public.html").read_text(encoding="utf-8")
    path = folder / "status.json"
    prior = read(path)
    if prior.get("songs") != songs or time.time()-prior.get("at",0)>7200:
        save_json(path, json.dumps(dict(at=int(data["at"]),songs=songs), ensure_ascii=False))
    (folder/"index.html").write_text(html,encoding="utf-8")
    (folder/".nojekyll").touch()
    pages = ("privacy.html", "terms.html")
    for page in pages:
        (folder / page).write_bytes(Path(page).read_bytes())
    files = ("status.json", "index.html", ".nojekyll", *pages)
    git("add", "--", *files)
    if git("diff","--cached","--name-only"):
        git("commit","-m","Refresh public song board","--", *files)
    if git("rev-list","--count","origin/main..HEAD")!="0":
        git("push","origin","HEAD:main")


if __name__ == "__main__":
    main()
