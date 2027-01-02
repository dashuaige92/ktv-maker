"""Match UtaTen's contextual kanji readings to an existing timed lyric."""

from difflib import SequenceMatcher
from html import unescape
import json
import logging
import os
import re
import unicodedata
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import urlopen

from ktv import INLINE, LINE, RUBY


BASE = "https://utaten.com"
PAGE = re.compile(r"/lyric/[a-z]{2}\d+/?$")
TAG = re.compile(r"<[^>]+>")
READING = re.compile(
    r'<span class="ruby">\s*<span class="rb">(.*?)</span>\s*'
    r'<span class="rt"[^>]*>(.*?)</span>\s*</span>', re.S,
)
# Standard HTML ruby may include fallback parentheses for older browsers.
RUBY_PAIR = re.compile(
    r"\s*(?:<rb>([^<>]+)</rb>|([^<>]+?))\s*"
    r"(?:<rp>[^<>]*</rp>\s*)?<rt>([^<>]+)</rt>\s*"
    r"(?:<rp>[^<>]*</rp>\s*)?", re.I,
)
# A single ruby element may annotate several successive base/reading pairs.
RUBY_GROUP = re.compile(r"<ruby>((?:(?!</?ruby>).)*?)</ruby>", re.I | re.S)
HTML_RUBY = re.compile(r"<ruby>" + RUBY_PAIR.pattern + r"</ruby>", re.I)


def split_ruby_group(group):
    content = group[1]
    pairs = []
    offset = 0
    while offset < len(content):
        pair = RUBY_PAIR.match(content, offset)
        if not pair:
            return group[0]
        pairs.append(f"<ruby>{pair[0]}</ruby>")
        offset = pair.end()
    return "".join(pairs) if len(pairs) > 1 else group[0]


DIV = re.compile(r"<div\b([^<>]*)>", re.I)
DIV_BODY = re.compile(r"(.*?)</div\s*>", re.S | re.I)
KANJI = re.compile(r"[㐀-䶿一-鿿々〆〇豈-﫿𠀀-𮯯]")
TIMED_MARKUP = re.compile(f"{INLINE.pattern}|{RUBY.pattern}")
TITLE = re.compile(r'<h2 class="newLyricTitle__main">\s*([^<]*)(?=<span(?! class="ruby")|</h2>)', re.S)
# Match the artist link and its name independently of presentation attributes.
ARTIST = re.compile(
    r"""<a\b[^>]*?\shref\s*=\s*(?:"(?:https://(?:www\.)?utaten\.com)?/artist/\d+/?"|"""
    r"""'(?:https://(?:www\.)?utaten\.com)?/artist/\d+/?')[^>]*>\s*"""
    r"""<span\b[^>]*?\sitemprop\s*=\s*(?:"name"|'name')[^>]*>(.*?)</span>""",
    re.S | re.I,
)


def normalized(text, symbols=()):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum() or c in symbols)


def visible_lrc(source, refresh_ruby=True, symbols=()):
    """Return normalized visible lyrics and their original character offsets."""
    letters, offsets = [], []
    line_start = 0
    for line in source.splitlines(keepends=True):
        timestamp = LINE.match(line)
        if timestamp:
            while extra := LINE.match(line, timestamp.end()):
                timestamp = extra
            start = timestamp.end()
            cursor = start
            while cursor < len(line):
                protected = TIMED_MARKUP.match(line, cursor)
                if protected:
                    ruby = RUBY.fullmatch(protected[0])
                    if ruby:
                        for letter in normalized(ruby[1], symbols):
                            letters.append(letter)
                            offsets.append((line_start + cursor, line_start + protected.end())
                                           if refresh_ruby and not ruby[2].startswith("py:") else None)
                    cursor = protected.end()
                    continue
                for letter in normalized(line[cursor], symbols):
                    letters.append(letter)
                    offsets.append((line_start + cursor, line_start + cursor + 1))
                cursor += 1
        line_start += len(line)
    return "".join(letters), offsets


def lyric_block(page):
    # Only accept a complete class token on the lyric container.
    for tag in DIV.finditer(page):
        classes = re.search(r"""\sclass\s*=\s*(["'])(.*?)\1""", tag[1], re.S | re.I)
        if classes and "hiragana" in classes[2].split():
            return DIV_BODY.match(page, tag.end())
    return None


def canonical_markup(page):
    page = re.sub(r"<span\b([^<>]*)>", canonical_ruby_span, page, flags=re.I)
    page = re.sub(r"<(ruby|rb|rt|rp|br|wbr)\s+[^<>]*>", r"<\1>", page, flags=re.I)
    return RUBY_GROUP.sub(split_ruby_group, page)


def parse_page(page, symbols=None):
    block = lyric_block(canonical_markup(page))
    if not block:
        return "", []
    lyrics = "\n".join(vocal_page_lines(block[1]))
    # Only retain punctuation sung on this page. Ordinary punctuation remains
    # irrelevant for matching, including in subtitle identity checks.
    if symbols is None:
        symbols = set()
    else:
        for base, _ in RUBY.findall(lyrics):
            symbols.update(c for c in unicodedata.normalize("NFKC", base)
                           if not c.isalnum() and not c.isspace())
    text, annotations, length, cursor = [], [], 0, 0
    for match in RUBY.finditer(lyrics):
        prefix = normalized(lyrics[cursor:match.start()], symbols)
        visible = normalized(match[1], symbols)
        text.extend((prefix, visible))
        length += len(prefix)
        if visible:
            annotations.append((length, length + len(visible), match[2]))
        length += len(visible)
        cursor = match.end()
    text.append(normalized(lyrics[cursor:], symbols))
    return "".join(text), annotations


def transfer(source, page, refresh_ruby=True):
    symbols = set()
    reference, ruby = parse_page(page, symbols)
    target, offsets = visible_lrc(source, refresh_ruby, symbols)
    if not target or not ruby:
        return source, 0, 0.0
    # An exact surrounding phrase disambiguates readings of repeated kanji.
    matcher = SequenceMatcher(None, reference, target, autojunk=False)
    blocks = [block for block in matcher.get_matching_blocks() if block.size >= 6]
    coverage = sum(block.size for block in blocks) / len(target)
    if coverage < 0.70:
        return source, 0, coverage
    replacements = []
    for start, end, reading in ruby:
        for block in blocks:
            if block.a <= start and end <= block.a + block.size:
                left = block.b + start - block.a
                positions = offsets[left:left + end - start]
                if not positions or any(pos is None for pos in positions):
                    break
                right = left + len(positions)
                if ((left and offsets[left - 1] == positions[0])
                        or (right < len(offsets) and offsets[right] == positions[-1])):
                    break
                spans = list(dict.fromkeys(positions))
                if any(a[1] != b[0] for a, b in zip(spans, spans[1:])):
                    break
                first, last = spans[0][0], spans[-1][1]
                literal = RUBY.sub(r"\1", source[first:last])
                replacements.append((first, last, f"｜{literal}《{reading}》"))
                break
    for start, end, text in reversed(replacements):
        source = source[:start] + text + source[end:]
    return source, len(replacements), coverage


def fetch(url):
    with urlopen(url, timeout=8) as response:
        return response.read().decode("utf-8-sig")


def validated_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in {"utaten.com", "www.utaten.com"} or not PAGE.fullmatch(parts.path):
        raise ValueError("Enter a UtaTen lyric page URL")
    return BASE + parts.path


def catalog_lyric_pages(title, artist):
    if title and artist:
        try:
            # Collaboration separators vary across catalogs. Search by title
            # but still require the full credit in both row and detail page.
            params = {"artist_name": artist, "title": title}
            if re.search(r"\w\s*[✕×]\s*\w", artist):
                del params["artist_name"]
            listing = fetch(BASE + "/lyric/search?" + urlencode(params))
        except (OSError, ValueError):
            listing = ""
        # Match both credits in the same result row before opening lyric pages.
        pages = {}
        listing = canonical_markup(listing)
        listing = HTML_RUBY.sub(lambda m: m[1] or m[2], listing)
        listing = READING.sub(r"\1", listing)
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", listing, re.S | re.I):
            artists, songs = set(), {}
            for link, label in re.findall(
                    r"""<a\b[^>]*?\shref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
                    row, re.S | re.I):
                target = unescape(link)
                if target.startswith("/"):
                    target = BASE + target
                if not re.fullmatch(r"https://(?:www\.)?utaten\.com/(?:artist/\d+|lyric/[a-z]{2}\d+)/?", target):
                    continue
                path = urlsplit(target).path
                text = unescape(TAG.sub("", label)).strip()
                if path.startswith("/artist/"):
                    if normalized(text) != normalized(artist):
                        continue
                    artists.add(path.rstrip("/"))
                elif same_title(text, title):
                    songs.setdefault(path.rstrip("/"), validated_url(target))
            if len(artists) == 1 and len(songs) == 1:
                pages.update(songs)
                if len(pages) == 5:
                    break
        if pages:
            return list(pages.values())
    return []


def search_lyric_pages(title, artist):
    key = os.environ.get("KTV_SERPAPI_KEY")
    if key:
        query = " ".join(filter(None, ("utaten", title, artist)))
        params = dict(engine="google", q=query, hl="ja", gl="jp", api_key=key)
        try:
            data = json.loads(fetch("https://serpapi.com/search.json?" + urlencode(params)))
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("Search provider returned an error")
        except (OSError, ValueError):
            logging.warning("Google lyric search unavailable; checking Yahoo! Japan.")
        else:
            pages = {}
            for result in data.get("organic_results") or []:
                link = result.get("link") if isinstance(result, dict) else None
                if not isinstance(link, str):
                    continue
                try:
                    page = validated_url(link)
                except ValueError:
                    continue
                pages.setdefault(page.rstrip("/"), page)
                if len(pages) == 5:
                    break
            return list(pages.values())

    query = " ".join(filter(None, (title, artist, "うたてん")))
    listing = unquote(fetch("https://search.yahoo.co.jp/search?" + urlencode({"p": query})))
    # Nested search redirects can encode the destination twice.
    # Decode only encoded destinations so other listing text stays intact.
    listing = re.sub(r"https%3a%2f%2f(?:www\.)?utaten\.com%2flyric%2f[a-z]{2}\d+(?:%2f)?", lambda m: unquote(m[0]),
                     listing, flags=re.I)
    # Search results may embed JSON-escaped URLs or delimit a
    # redirect destination with /RK=... after its trailing slash.
    listing = re.sub(r"\\(?:/|u002[fF])", "/", listing)
    links = re.finditer(
        r"https://(?:www\.)?utaten\.com(/lyric/[a-z]{2}\d+/?)(?:(?![\w/-])|(?=/RK=\d+\b))", listing)
    pages = {}
    for link in links:
        path = link[1]
        pages.setdefault(path.rstrip("/"), BASE + path)
        if len(pages) == 5:
            break
    return list(pages.values())


def title_dividers(name):
    # A paired long mark can frame an English subtitle. Preserve vowel
    # length in the Japanese stem and require the entire subtitle.
    return re.sub(r"ー\s*([A-Za-z0-9]+(?:\s+[A-Za-z0-9]+)+)\s*ー$", r" - \1 -", name)


def same_title(heading, title):
    title = title_dividers(title.strip())
    name = title_dividers(unescape(heading).strip())
    if normalized(name) == normalized(title):
        return True
    base = re.split(r"\s+(?:feat\.|featuring\b|ft\.)\s*", name, maxsplit=1, flags=re.I)[0]
    return bool(normalized(base)) and normalized(base) == normalized(title)


def romanized_title_matches(heading, title):
    title = title_dividers(title.strip())
    name = title_dividers(unescape(heading).strip())
    if not (re.search(r"[ぁ-ヿ]", name) or KANJI.search(name)):
        return False
    key = normalized(title)
    if not key.isascii() or not re.search("[a-z]", key):
        return False
    from interleaved import converter
    reading = "".join(token["hepburn"] for token in converter().convert(name))
    return normalized(reading) == key


def title_text(page):
    # A styled subtitle or version can precede the final lyrics label.
    # Match the class token independently of attribute order and styling.
    heading = None
    for candidate in re.finditer(r"<(h[12])\b([^>]*)>(.*?)</\1\s*>", page, re.S | re.I):
        classes = re.search(r"""\sclass\s*=\s*(["'])(.*?)\1""", candidate[2], re.S | re.I)
        if classes and "newLyricTitle__main" in classes[2].split():
            heading = candidate
            break
    if not heading:
        match = TITLE.search(page)
        return match[1] if match else ""
    # The label may have a separate styling span. Keep all version text.
    body = re.sub(r"<span\b[^>]*>\s*歌詞\s*</span>\s*$", "", heading[3], flags=re.I)
    if re.search(r'<(?!/?span\b)|class="(?:ruby|rt|rb)"', body):
        return ""
    return TAG.sub("", body).strip()


def canonical_ruby_span(match):
    classes = re.search(r"""\sclass\s*=\s*(["'])(.*?)\1""", match[1], re.S | re.I)
    if classes:
        roles = {"ruby", "rb", "rt"}.intersection(classes[2].split())
        if len(roles) == 1:
            return f'<span class="{roles.pop()}">'
    return match[0]


def lyric_lines(title, artist, url="", *, allow_romaji=False):
    return next(iter_lyric_pages(title, artist, url, allow_romaji=allow_romaji), ([], artist, ""))


class ConfirmedLyrics(list):
    """UtaTen text from a selected page or an exact song and artist match."""

    def __init__(self, lines, title=None):
        super().__init__(lines)
        self.title = title


def vocal_lyric_pages(title, artist, url="", *, allow_romaji=False, catalog_first=False):
    """Yield search results for independent verification against the vocals."""
    if catalog_first and not url:
        for candidate in catalog_lyric_pages(title, artist):
            try:
                for lines, credited, page in iter_lyric_pages(
                        title, artist, candidate, allow_romaji=False, verify_vocals=True):
                    if lines.title and same_title(lines.title, title) and normalized(credited) == normalized(artist):
                        yield lines, credited, page
                        return
            except (OSError, UnicodeError):
                continue
    yield from iter_lyric_pages(title, artist, url, allow_romaji=allow_romaji, verify_vocals=True)


def iter_lyric_pages(title, artist, url, *, allow_romaji, verify_vocals=False):
    if url:
        urls = [validated_url(url)]
    else:
        search_title = title
        if allow_romaji and artist:
            # Japanese listings may share only the subtitle with the Topic
            # spelling. Keep the original title for all identity checks below.
            parts = re.fullmatch(
                r"[A-Za-z][A-Za-z '’]*\s+[-–—]\s*"
                r"([A-Za-z0-9]+(?:\s+[A-Za-z0-9]+)+)\s*[-–—]", title.strip())
            if parts:
                search_title = parts[1]
        terms = [search_title]
        if search_title != title:
            terms.append(title)
        if (allow_romaji and normalized(artist or "")
                and (search_title != title
                     or re.fullmatch(r"[A-Za-z][A-Za-z '’]*", title.strip()))):
            terms.append("")

        localized_search = (verify_vocals and len(terms) == 2 and not terms[-1]
                            and artist.isascii() and re.fullmatch(r"[A-Za-z]+", title))

        def discover():
            # Unrelated hits should not suppress a more useful query. Finish
            # each listing for ambiguity checks and share one page budget.
            seen = set()
            remaining = ()
            for index, term in enumerate(terms):
                if phonetic or len(seen) >= 5:
                    return
                try:
                    if localized_search and not term:
                        listing = search_lyric_pages(title, None)
                    else:
                        listing = search_lyric_pages(term, artist)
                except (OSError, ValueError):
                    if not index and not verify_vocals:
                        raise
                    listing = []
                if localized_search:
                    # Reserve two slots for localized credits, filling unused
                    # slots from the first listing within the same page cap.
                    if index == 0:
                        listing, remaining = listing[:3], listing[3:]
                    else:
                        listing = [*listing, *remaining]
                for link in listing:
                    key = link.rstrip("/")
                    if key not in seen:
                        seen.add(key)
                        yield link
                        if len(seen) >= 5:
                            return

        urls = discover()
    matches = []
    phonetic = []
    unconfirmed = []
    for candidate in urls:
        try:
            page = fetch(candidate)
        except (OSError, UnicodeError):
            if url or not verify_vocals:
                raise
            continue
        # Normalize presentation attributes before extracting both the
        # contextual title reading and the unannotated lyric lines.
        page = canonical_markup(page)
        # Ruby spans can precede the heading's trailing label. Preserve
        # the complete title including any version after the last ruby.
        # Layout breaks can split a Japanese title from its Latin subtitle.
        # Keep all text on both sides for the exact and phonetic checks.
        title_page = re.sub(r"<(?:br|wbr)\s*/?>", " ", page, flags=re.I)
        # Convert only simple base/reading pairs. Keep surrounding version text.
        title_page = HTML_RUBY.sub(
            lambda m: f'<span class="ruby"><span class="rb">{m[1] or m[2]}</span>'
                      f'<span class="rt">{m[3]}</span></span>', title_page)
        heading = title_text(READING.sub(r"\1", title_page))
        # Strip complete pronunciation pairs before matching the artist.
        # Otherwise the first nested closing span truncates the credit,
        # or native ruby adds the pronunciation to the artist name.
        credit_page = HTML_RUBY.sub(lambda m: m[1] or m[2], page)
        credit_page = READING.sub(r"\1", credit_page)
        credit, lyric = ARTIST.search(credit_page), lyric_block(page)
        if not lyric:
            continue
        credited = unescape(TAG.sub("", credit[1])).strip() if credit else ""
        if verify_vocals:
            if lines := vocal_page_lines(lyric[1]):
                if url or (heading and artist and credited and same_title(heading, title)
                           and normalized(credited) == normalized(artist)):
                    yield ConfirmedLyrics(lines, unescape(heading)), credited, candidate
                    return
                unconfirmed.append((lines, credited, candidate))
            continue
        if not (heading and credit):
            continue
        if not url and artist and normalized(credited) != normalized(artist):
            continue
        exact = url or same_title(heading, title)
        if not exact:
            if not (allow_romaji and normalized(artist or "")):
                continue
            # Prefer the publisher's contextual reading over a dictionary
            # guess for ambiguous kanji.
            # Keep Latin subtitle spelling even when it has a kana gloss.
            # Use contextual readings for Japanese text in the same heading.
            def title_reading(match):
                base = unescape(match[1])
                if re.search(r"[ぁ-ヿ]", base) or KANJI.search(base):
                    return match[2]
                return match[1]

            reading = title_text(READING.sub(title_reading, title_page))
            if not reading or not romanized_title_matches(reading, title):
                continue
        if lines := plain_page_lines(lyric[1]):
            if not exact:
                phonetic.append((lines, credited, candidate))
                continue
            matches.append((lines, credited, candidate))
            if artist or url:
                break
    yield from unconfirmed
    matches = matches or phonetic
    if len(matches) == 1:
        yield matches[0]


def vocal_page_lines(markup):
    """Keep pronunciation and surface together through recording verification."""
    def pair(base, reading):
        base = TAG.sub("", base).strip()
        reading = TAG.sub("", reading).strip()
        if base and re.fullmatch(r"[ぁ-ゖァ-ヺー・ \t]+", reading) and re.search("[ぁ-ゖァ-ヺ]", reading):
            return f"｜{base}《{reading}》"
        return base

    markup = HTML_RUBY.sub(lambda m: pair(m[1] or m[2], m[3]), markup)
    return plain_page_lines(READING.sub(lambda m: pair(m[1], m[2]), markup))


def plain_page_lines(markup):
    body = HTML_RUBY.sub(lambda m: m[1] or m[2], markup)
    body = READING.sub(lambda match: match[1], body)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
    return [line.strip() for line in unescape(TAG.sub("", body)).splitlines() if line.strip()]


def metadata(source, tag):
    match = re.search(rf"^\[{tag}:([^\r\n]*)\][ \t]*$", source, re.M | re.I)
    return match[1].strip() if match else ""


def reference(source, title="", artist="", url="", refresh_ruby=True):
    if url:
        candidates = [validated_url(url)]
    else:
        title = title or metadata(source, "ti")
        artist = artist or metadata(source, "ar")
        first = next((RUBY.sub(r"\1", INLINE.sub("", LINE.sub("", line))).strip()
                      for line in source.splitlines() if LINE.match(line) and KANJI.search(line)), "")
        params = {"title": title, "artist_name": artist} if title else {"body": first[:30]}
        if not title and len(normalized(first)) < 5:
            return source, 0, None
        try:
            listing = fetch(BASE + "/lyric/search?" + urlencode(params))
        except OSError:
            listing = ""
        paths = re.findall(r'href=["\'](/lyric/[a-z]{2}\d+/?)(?=["\'])', listing)
        candidates = [BASE + path for path in paths]
        if not candidates:
            candidates = search_lyric_pages(title or first[:30], artist if title else "")
        candidates = list(dict.fromkeys(candidates))[:5]
    best = (source, 0, 0.0, None)
    for candidate in candidates:
        annotated, count, coverage = transfer(source, fetch(candidate), refresh_ruby)
        if count and coverage > best[2]:
            best = (annotated, count, coverage, candidate)
            if coverage >= 0.98:
                break
    return best[0], best[1], best[3]
