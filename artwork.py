"""Find release artwork or use the thumbnail of the source video."""

from io import BytesIO
import re
from urllib.error import URLError
from urllib.request import urlopen

from PIL import Image, ImageOps

from lookup import get_json


def title_key(value):
    value = re.sub(r"\s+-\s+(?:single|ep)$", "", value, flags=re.I)
    return "".join(char for char in value.casefold() if char.isalnum())


def release_cover(track, artist, album):
    result = get_json("https://itunes.apple.com/search", term=f"{track} {artist}",
                      entity="song", limit=20)
    matches = [item for item in result.get("results", [])
               if title_key(item.get("trackName", "")) == title_key(track)
               and title_key(item.get("artistName", "")) == title_key(artist)
               and (not album or title_key(item.get("collectionName", "")) == title_key(album))
               and item.get("artworkUrl100")]
    covers = {item["artworkUrl100"] for item in matches}
    if len(covers) == 1:
        return next(iter(covers)).replace("/100x100", "/1200x1200")
    return None


def cache_cover(url, destination):
    limit = 12 * 1024 * 1024
    if not url.startswith("https://"):
        raise ValueError("Artwork source must use HTTPS")
    with urlopen(url, timeout=12) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Artwork exceeded the download limit")
    with Image.open(BytesIO(data)) as image:
        if min(image.size) < 120:
            raise ValueError("Artwork resolution is too small")
        cover = ImageOps.exif_transpose(image).convert("RGB")
        cover.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        pending = destination.with_suffix(".tmp")
        cover.save(pending, format="PNG")
        pending.replace(destination)
    return destination


def source_cover(destination, source_metadata, title, artist):
    if destination.is_file():
        return destination
    try:
        cover = release_cover(source_metadata.get("track") or title, artist,
                              source_metadata.get("album"))
    except (URLError, TimeoutError, ValueError):
        cover = None
    for url in (cover, source_metadata.get("thumbnail")):
        if not url:
            continue
        try:
            return cache_cover(url, destination)
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return None
