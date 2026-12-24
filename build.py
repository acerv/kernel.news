"""
kernel.news: collect Linux kernel news and build a static site.

    python3 build.py              fetch the feeds and write public/
    python3 build.py --offline    rebuild public/ from the archive, no network
    python3 build.py --full       ignore HTTP caching and re-read every feed
    python3 build.py --serve      build, then serve public/ on http://127.0.0.1:8000

Standard library only. Sources and sorting rules live in config.py, the page in
template/ (markup, styles and script, joined into one file by the build), and
the files copied into the site as they are in static/.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import functools
import hashlib
import html
import http.server
import itertools
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path

import config

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "template"
CHANGELOG = ROOT / "changelog.json"
STATIC = ROOT / "static"
ARCHIVE = ROOT / "archive" / "news.json"

DAY = 24 * 60 * 60
MAX_FEED_BYTES = 8 << 20
ATOM = "{http://www.w3.org/2005/Atom}"
CVE_PAGE = 200  # entries in a page of lore's search results
LAST_RC = 10  # the last release candidate a CVE search looks for

FILTERED, SELECTED, DONT_MISS = 0, 1, 2


def slug(text: str) -> str:
    """
    Reduce a name to lower-case letters and digits joined by dashes.

    :param text: the name, such as "Hacker News"
    :return: the slug, such as "hacker-news"
    """
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


USER_AGENT = f"{slug(config.SITE_TITLE)}/1.0 (static feed aggregator)"

# Sources by key. Feeds that share a name (LWN headlines and LWN features) are
# one source to the reader, so they share a key.
SOURCES = {}
for _source in config.SOURCES:
    _source["key"] = slug(_source["name"])
    SOURCES.setdefault(_source["key"], _source)


# --- Text and links
class _TextExtractor(HTMLParser):
    """
    Collect the text of an HTML fragment, with a space where a block ends.
    """

    BLOCK_TAGS = frozenset(
        [
            "p",
            "br",
            "div",
            "li",
            "tr",
            "h1",
            "h2",
            "h3",
            "h4",
            "pre",
            "blockquote",
            "td",
            "th",
            "dd",
            "dt",
        ]
    )
    HIDDEN_TAGS = ("script", "style")

    def __init__(self) -> None:
        """
        Start with no text collected.
        """
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        """
        Stop collecting inside a script or a style; put a space where a block starts.

        :param tag: the element's name
        :param attrs: the element's attributes, not used
        """
        if tag in self.HIDDEN_TAGS:
            self.hidden_depth += 1
        elif tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        """
        Collect again after a script or a style; put a space where a block ends.

        :param tag: the element's name
        """
        if tag in self.HIDDEN_TAGS and self.hidden_depth:
            self.hidden_depth -= 1
        elif tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        """
        Keep a piece of text, unless it is inside a script or a style.

        :param data: the text
        """
        if not self.hidden_depth:
            self.parts.append(data)


def plain_text(markup: str | None) -> str:
    """
    Turn HTML into one line of text.

    :param markup: the HTML, or None
    :return: the text, with every run of white space reduced to one space
    """
    if not markup:
        return ""
    extractor = _TextExtractor()
    extractor.feed(markup)
    extractor.close()
    return re.sub(r"\s+", " ", "".join(extractor.parts)).strip()


def shorten(text: str, limit: int = 260) -> str:
    """
    Cut a summary at the end of a sentence when one is near, else at a word.

    :param text: the summary
    :param limit: the most characters to keep
    :return: the summary, ending with an ellipsis when it was cut short
    """
    text = re.sub(r"\s*\.\.\.$", "…", text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    floor = limit * 0.55
    sentence_end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if sentence_end >= floor:
        return cut[: sentence_end + 1]
    # A break has to be near the end: an early space would cut the text to one word.
    space = cut.rfind(" ")
    end = space if space >= floor else limit - 1
    return cut[:end].rstrip(" ,;:—–-(") + "…"


def clean_url(url: str | None) -> str | None:
    """
    Tidy a link: tracking parameters and the fragment are dropped.

    :param url: the link as the feed gives it, or None
    :return: the link, or None when it is not an http(s) address
    """
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    query = "&".join(
        parameter
        for parameter in parts.query.split("&")
        if not parameter.lower().startswith("utm_")
    )
    return parts._replace(
        netloc=parts.netloc.lower(), path=parts.path or "/", query=query, fragment=""
    ).geturl()


def url_key(url: str) -> str:
    """
    Reduce a link to what makes two links the same article.

    :param url: the link
    :return: the link without scheme, ``www.`` and trailing slash
    """
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def merge_refs(refs: list, more: list) -> list:
    """
    Join two lists of links, leaving out what is already there.

    :param refs: links as ``[label, url]`` pairs
    :param more: the links to add
    :return: ``refs`` followed by the links of ``more`` that are not among them yet
    """
    linked = {url_key(url) for _, url in refs}
    return refs + [ref for ref in more if url_key(ref[1]) not in linked]


def story_id(key: str) -> str:
    """
    Make the short id a story is known by.

    :param key: what identifies the story, usually the result of :func:`url_key`
    :return: ten hexadecimal digits
    """
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def host_of(url: str) -> str:
    """
    Name the site a link points to.

    :param url: the link
    :return: the host name without ``www.``
    """
    return re.sub(r"^www\.", "", urllib.parse.urlsplit(url).netloc)


def parse_date(text: str | None) -> int | None:
    """
    Read a date as feeds write it: RFC 822 or ISO 8601.

    :param text: the date, or None
    :return: the Unix timestamp, or None when the text is not a date
    """
    if not text:
        return None
    text = text.strip()
    try:
        date = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            date = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=dt.UTC)
    return int(date.timestamp())


def utc(timestamp: int) -> dt.datetime:
    """
    Turn a Unix timestamp into a date in UTC.

    :param timestamp: seconds since 1970
    :return: the date and time, aware of its time zone
    """
    return dt.datetime.fromtimestamp(timestamp, dt.UTC)


# --- Keyword matching
def word_patterns(terms: list[str]) -> list[re.Pattern]:
    """
    Compile one of the keyword lists of config.py.

    :param terms: regular expressions, one per keyword
    :return: patterns that match the keywords as whole words, in any case
    """
    return [re.compile(rf"(?<!\w)(?:{term})(?!\w)", re.IGNORECASE) for term in terms]


def count_matches(patterns: list[re.Pattern], text: str) -> int:
    """
    Count how many of the patterns occur in a text.

    :param patterns: the compiled keywords
    :param text: the text to search
    :return: the number of patterns found, each counted once
    """
    return sum(1 for pattern in patterns if pattern.search(text))


STRONG = word_patterns(config.STRONG)
WEAK = word_patterns(config.WEAK)
NEGATIVE = word_patterns(config.NEGATIVE)
TOPIC_KEYWORDS = [
    (topic["id"], word_patterns(topic["keywords"])) for topic in config.TOPICS
]
TOPIC_SOFT_KEYWORDS = [
    (topic["id"], word_patterns(topic["soft"]))
    for topic in config.TOPICS
    if topic.get("soft")
]

# Kernel versions in prose: "Linux 7.4-rc7", "the 7.4 kernel", "Kernel prepatch 7.4-rc7".
# Each pattern captures (word before, major, minor, patch, -rcN).
_VERSION = r"v?(\d+)\.(\d+)(?:\.(\d+))?(-rc\d+)?(?!\w)(?!\.\d)"
VERSION_PATTERNS = [
    re.compile(
        r"(?:(?<![\w-])([\w/-]+)\s+)?(?<!\w)Linux(?:\s+kernel)?\s+" + _VERSION,
        re.IGNORECASE,
    ),
    re.compile(r"()(?<!\w)kernels?(?:\s+prepatch)?\s+" + _VERSION, re.IGNORECASE),
    re.compile(
        r"()(?<![\w.])"
        + _VERSION
        + r"\s+(?:(?:stable|longterm|mainline)\s+)?kernel(?!\w)",
        re.IGNORECASE,
    ),
]

RELEASE_WORDS = re.compile(
    r"(?<!\w)released?(?!\w)|(?<!\w)is out(?!\w)|now available|officially|prepatch|release candidate",
    re.IGNORECASE,
)
RELEASE_TITLE = re.compile(
    r"merge window|stable kernels?|kernel prepatch|linux-next", re.IGNORECASE
)


def kernel_versions(text: str, mainline_major: int) -> list[str]:
    """
    List the kernel versions a text names, such as ``["7.4-rc7"]``.

    "Alpine Linux 3.25" is a distribution, not a kernel, and a major version far
    from the current one is something else too: both are left out.

    :param text: a title or a summary
    :param mainline_major: the major version of the current mainline kernel
    :return: the versions in the order they appear, each one once
    """
    found = []
    for pattern in VERSION_PATTERNS:
        for match in pattern.finditer(text):
            word_before, major, minor, patch, rc = match.groups()
            if word_before and word_before.lower().split("/")[0] in config.DISTRO_WORDS:
                continue
            if not mainline_major - 2 <= int(major) <= mainline_major + 1:
                continue
            version = f"{major}.{minor}"
            if patch:
                version += f".{patch}"
            if rc:
                version += rc.lower()
            if version not in found:
                found.append(version)
    return found


# --- Fetching and parsing feeds
def fetch(source: dict, cache: dict, full: bool) -> tuple[bytes | None, dict]:
    """
    Download a feed.

    :param source: the source's entry in config.SOURCES
    :param cache: what earlier downloads stored, by source id
    :param full: ask for the whole feed even when the cached copy is current
    :return: the body and the cache entry to store; the body is None when the
        server says the feed has not changed
    :raises urllib.error.URLError: when the server cannot be reached or refuses
    :raises ValueError: when the response is larger than MAX_FEED_BYTES
    """
    request = urllib.request.Request(
        source["url"],
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/atom+xml, application/rss+xml, application/json, "
            "application/xml;q=0.9, */*;q=0.5",
        },
    )
    cached = cache.get(source["id"]) or {}
    same_address = cached.get("url") == source["url"]
    if not full and same_address and source.get("kind") != "releases":
        if cached.get("etag"):
            request.add_header("If-None-Match", cached["etag"])
        if cached.get("modified"):
            request.add_header("If-Modified-Since", cached["modified"])
    try:
        body, headers = download(request)
    except urllib.error.HTTPError as error:
        if error.code == 304:
            return None, cached
        raise
    return body, {
        "url": source["url"],
        "etag": headers.get("ETag"),
        "modified": headers.get("Last-Modified"),
    }


def download(request: urllib.request.Request) -> tuple[bytes, Message]:
    """
    Download what a request asks for.

    :param request: the request
    :return: the body and the headers of the response
    :raises urllib.error.URLError: when the server cannot be reached or refuses
    :raises ValueError: when the response is larger than MAX_FEED_BYTES
    """
    with urllib.request.urlopen(request, timeout=config.TIMEOUT) as response:
        body = response.read(MAX_FEED_BYTES + 1)
        if len(body) > MAX_FEED_BYTES:
            raise ValueError(f"response larger than {MAX_FEED_BYTES >> 20} MiB")
        return body, response.headers


def _tag_name(tag: object) -> str:
    """
    Name an XML element without its namespace.

    :param tag: the element's tag; not a string for comments and the like
    :return: the name in lower case, or an empty string
    """
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _markup(element: ET.Element) -> str:
    """
    Read the content of a feed element as HTML.

    RSS always carries HTML. Atom does when the type says so; otherwise the
    content is plain text, where ``<TASK>`` is a word and not a tag.

    :param element: a title, a summary or a content element
    :return: the content, as HTML
    """
    text = "".join(element.itertext())
    if element.tag.startswith(ATOM) and element.get("type") != "html":
        return html.escape(text)
    return text


def parse_feed(body: bytes) -> list[dict]:
    """
    Read the entries of an RSS 2.0 or Atom feed.

    :param body: the feed as downloaded
    :return: one dict per entry, with the keys title, link, date, summary,
        content and comments where the feed has them
    :raises xml.etree.ElementTree.ParseError: when the feed is not well-formed
    """
    entries = []
    for element in ET.fromstring(body).iter():
        if _tag_name(element.tag) not in ("item", "entry"):
            continue
        entry, dates = {}, {}
        for child in element:
            name, text = _tag_name(child.tag), (child.text or "").strip()
            if name == "title":
                entry["title"] = _markup(child)
            elif name == "link":
                href = child.get("href")  # Atom keeps the address in an attribute
                if href:
                    if child.get("rel", "alternate") == "alternate":
                        entry.setdefault("link", href)
                elif text:
                    entry.setdefault("link", text)
            elif name in ("description", "summary"):
                entry["summary"] = _markup(child)
            elif name in ("encoded", "content"):
                content = _markup(child)
                if content.strip():
                    entry.setdefault("content", content)
            elif name in ("pubdate", "published", "updated", "date"):
                dates[name] = text
            elif name == "comments":
                entry["comments"] = text
        for name in ("published", "pubdate", "date", "updated"):
            if name in dates:
                entry["date"] = dates[name]
                break
        entries.append(entry)
    return entries


# --- From feed entries to stories
def story_from_entry(source: dict, entry: dict, now: int) -> dict | None:
    """
    Turn a feed entry into a story.

    :param source: the source's entry in config.SOURCES
    :param entry: the entry, as :func:`parse_feed` returns it
    :param now: the time of this run, as a Unix timestamp
    :return: the story, or None when the entry is unusable, unwanted or too old
    """
    if source.get("kind") == "mastodon":
        entry = _entry_from_post(entry)
    title = plain_text(entry.get("title"))
    url = clean_url(entry.get("link"))
    if not title or not url:
        return None
    if any(
        re.search(pattern, title, re.IGNORECASE) for pattern in source.get("drop", [])
    ):
        return None
    published = min(parse_date(entry.get("date")) or now, now)
    if now - published > config.BACKFILL_DAYS * DAY:
        return None
    text = plain_text(entry.get("summary")) or plain_text(entry.get("content"))
    story = {
        "id": story_id(url_key(url)),
        "source": source["key"],
        "title": title,
        "url": url,
        "published": published,
        "summary": shorten(text),
        "refs": [[source["name"], url]],
    }
    apply_source_quirks(source, entry, story)
    return story


def _entry_from_post(post: dict) -> dict:
    """
    Turn a Mastodon post, which has no title, into an entry like those of other feeds.

    The title is the start of the first paragraph. The link is the first one in the
    text that is not a hashtag or a person, and the post counts as its discussion.

    :param post: the post, as :func:`parse_feed` returns it
    :return: the entry
    """
    link_pattern = r'<a href="([^"]+)" target="_blank".*?</a>'
    markup = (post.get("summary") or "").replace("&quot;&quot;", "&quot;")
    links = re.findall(link_pattern, markup)
    markup = re.sub(link_pattern, "", markup)
    first_paragraph = plain_text(markup.split("</p>")[0]).replace("#", "")
    title = shorten(first_paragraph, 120).rstrip(" :.")
    # Posts end with a row of hashtags.
    text = re.sub(r"(\s+#\w+)+$", "", plain_text(markup)).replace("#", "")
    if not title.endswith("…"):
        text = text[len(title) :].lstrip(" :.")
    return {
        "title": html.escape(title),
        "link": html.unescape(links[0]) if links else post.get("link"),
        "comments": post.get("link"),
        "summary": html.escape(text),
        "date": post.get("date"),
    }


def apply_source_quirks(source: dict, entry: dict, story: dict) -> None:
    """
    Handle what one feed does differently from the others.

    :param source: the source's entry in config.SOURCES
    :param entry: the feed entry
    :param story: the story made from it, changed in place
    """
    source_id = source["id"]
    if source_id.startswith("lwn"):
        # "[$]" marks an article that is for subscribers during its first week.
        if story["title"].startswith("[$] "):
            story["title"] = story["title"][4:]
            story["paywalled"] = 1
    elif source_id == "planet":
        story["title"] = _tidy_planet_title(story["title"])
    elif source_id == "9to5linux":
        summary = plain_text(entry.get("summary"))
        story["summary"] = shorten(
            re.sub(r"\s*The post .* appeared first on .*$", "", summary)
        )
    elif source_id == "hn":
        _read_hacker_news(entry, story)
        _link_thread(source, entry, story)
    elif source_id == "lobsters":
        story["summary"] = ""  # the feed only has a link to the thread there
        _link_thread(source, entry, story)
    elif source_id == "kernellogger":
        _link_thread(source, entry, story)
    elif source_id == "cve":
        _read_cve_announcement(entry, story)


def _tidy_planet_title(title: str) -> str:
    """
    Remove what the planet feed repeats in its titles.

    :param title: the title as the feed gives it
    :return: the title without the blog's label and the doubled name
    """
    # "Dave Airlie (blogspot): not waking up the GPU" -> "Dave Airlie: not waking up the GPU"
    title = re.sub(r"^([^:]{2,40}?) \([^)]*\):", r"\1:", title)
    # "LPC: LPC 2026 is sold out" -> "LPC 2026 is sold out"
    return re.sub(r"^([^:]{2,40}): \1\b", r"\1", title)


def _read_hacker_news(entry: dict, story: dict) -> None:
    """
    Read the score of a Hacker News entry.

    The feed's summary carries the points and the number of comments.

    :param entry: the feed entry
    :param story: the story made from it, changed in place
    """
    raw = entry.get("summary") or ""
    points = re.search(r"Points:\s*(\d+)", raw)
    comments = re.search(r"Comments:\s*(\d+)", raw)
    story["points"] = int(points.group(1)) if points else 0
    story["comments"] = int(comments.group(1)) if comments else 0
    story["summary"] = ""


def _link_thread(source: dict, entry: dict, story: dict) -> None:
    """
    Link a story to the article and to the thread that discusses it.

    :param source: the source's entry in config.SOURCES
    :param entry: the feed entry
    :param story: the story made from it, changed in place
    """
    thread = clean_url(entry.get("comments"))
    if thread and url_key(thread) != url_key(story["url"]):
        story["refs"] = [
            [host_of(story["url"]), story["url"]],
            [source["name"], thread],
        ]


def _read_cve_announcement(entry: dict, story: dict) -> None:
    """
    Summarise a CVE announcement with the description of the fix.

    The subject repeated at its start and the boilerplate at its end are left out.

    :param entry: the feed entry
    :param story: the story made from it, changed in place
    """
    body = plain_text(entry.get("content"))
    resolved = re.search(r"vulnerability has been resolved:\s*(.*)", body)
    if not resolved:
        return
    text = resolved.group(1)
    subject = story["title"].split(": ", 1)[-1]
    if text.startswith(subject):
        text = text[len(subject) :].strip()
    boilerplate = r"\s(?:The Linux kernel CVE team|Affected and fixed versions)"
    story["summary"] = shorten(re.split(boilerplate, text)[0])


def kernel_series(version: str) -> str:
    """
    Give the series a kernel version belongs to.

    :param version: the version, such as "7.4-rc7" or "6.18.70"
    :return: its major and minor numbers, such as "7.4"
    """
    return ".".join(version.split("-")[0].split(".")[:2])


def stories_from_releases(releases: dict) -> tuple[list[dict], dict]:
    """
    Turn kernel.org's releases.json into stories and the status box data.

    :param releases: the parsed file
    :return: one story per release, and the current releases by kind (mainline,
        stable, longterm, next)
    """
    stories = []
    status: dict = {"stable": [], "longterm": []}
    for release in releases.get("releases", []):
        moniker = release.get("moniker")
        version = str(release.get("version", ""))
        released = int((release.get("released") or {}).get("timestamp") or 0)
        url = clean_url(release.get("changelog") or release.get("gitweb"))
        url = url or "https://www.kernel.org/"
        if not version or not released:
            continue

        entry = {"version": version, "released": released, "url": url}
        if release.get("iseol"):
            entry["eol"] = 1
        if moniker == "mainline":
            status["mainline"] = entry
        elif moniker == "linux-next":
            status["next"] = entry
            continue  # shown in the status box, not a story
        elif moniker in ("stable", "longterm"):
            status[moniker].append(entry)
        else:
            continue

        series = kernel_series(version)
        candidate = re.search(r"-rc(\d+)$", version)
        if candidate:
            title = f"Linux {version}"
            summary = (
                f"Release candidate {candidate.group(1)} of the {series} "
                f"development cycle, tagged by Linus Torvalds."
            )
        elif re.fullmatch(r"\d+\.\d+", version):
            title = f"Linux {version} released"
            summary = (
                f"A new mainline kernel is out. The merge window for the next release "
                f"opens now, and {version}.y stable updates will follow."
            )
        else:
            title = f"Linux {version}"
            kind = "Longterm" if moniker == "longterm" else "Stable"
            summary = f"{kind} maintenance update for the {series} series."
            if release.get("iseol"):
                summary += " This series has reached end of life."

        announcement = "https://lore.kernel.org/lkml/?q=" + urllib.parse.quote(
            f's:"Linux {version}"'
        )
        stories.append(
            {
                "id": story_id("kernel.org/release/" + version),
                "source": "kernel-org",
                "title": title,
                "url": url,
                "published": released,
                "summary": summary,
                "refs": [["kernel.org", url], ["Announcement", announcement]],
                "version": version,
            }
        )
    return stories, status


def development_cycle(status: dict, now: int) -> dict | None:
    """
    Work out where the development cycle stands, for the bar under the status box.

    The dates are estimates from the usual rhythm: two weeks of merge window,
    then seven weekly release candidates.

    :param status: the current releases, as :func:`stories_from_releases` returns them
    :param now: the time of this run, as a Unix timestamp
    :return: the steps of the cycle, the index of the current one and a sentence
        about it; None when the mainline version is not known
    """
    mainline = status.get("mainline")
    if not mainline:
        return None
    match = re.fullmatch(r"\d+\.\d+(?:-rc(\d+))?", mainline["version"])
    if not match:
        return None

    def day(timestamp: int) -> str:
        """
        Write a date the short way.

        :param timestamp: a Unix timestamp
        :return: the date, such as "Fri 18 Dec"
        """
        return utc(timestamp).strftime("%a %-d %b")

    candidate = int(match.group(1) or 0)
    candidates = max(7, candidate)
    steps = ["merge window", *(f"rc{n}" for n in range(1, candidates + 1)), "release"]

    if candidate:
        weeks_left = 1 if candidate >= 7 else 8 - candidate
        expected = mainline["released"] + weeks_left * 7 * DAY
        note = "Final release expected "
        note += f"around {day(expected)}" if expected > now else "any day now"
        if candidate == 7:
            note += ", or a week later if an rc8 is needed"
        return {"steps": steps, "current": candidate, "note": note}

    expected = mainline["released"] + 14 * DAY
    note = "Merge window open, rc1 expected "
    note += f"around {day(expected)}" if expected > now else "any day now"
    return {"steps": steps, "current": 0, "note": note}


# --- Rating and sorting stories (the rules are explained in config.py)
def cve_cycles(status: dict) -> list[str]:
    """
    Choose the mainline cycles whose CVE fixes the status box counts.

    The count of a cycle stays small for weeks after its rc1, as CVEs are
    announced long after their fix: until the release, the count of the previous
    cycle follows it. That cycle is the newest stable series.

    :param status: the current releases, as :func:`stories_from_releases` returns them
    :return: the current cycle, such as "7.5", then the previous one, such as
        "7.4", while the current one is in its release candidates
    """
    mainline = status.get("mainline")
    if not mainline:
        return []
    cycles = [kernel_series(mainline["version"])]
    if "-rc" in mainline["version"] and status.get("stable"):
        stable = (kernel_series(release["version"]) for release in status["stable"])
        cycles.append(
            max(stable, key=lambda series: [int(n) for n in series.split(".")])
        )
    return cycles


def cve_search(cycle: str) -> str:
    """
    Search the CVE announcements whose fix is in a mainline cycle.

    Each announcement names the first version that carries each fix: a release
    candidate of the cycle, or the release for what was merged after the last one.

    :param cycle: the cycle, such as "7.4"
    :return: the address of the search on lore
    """
    versions = [f"{cycle}-rc{n}" for n in range(1, LAST_RC + 1)] + [cycle]
    query = " OR ".join(f'"fixed in {version} with commit"' for version in versions)
    home = SOURCES["linux-cve-announce"]["home"]
    return home + "?" + urllib.parse.urlencode({"q": query})


def count_cves(search: str) -> int:
    """
    Count the CVEs that a search of the CVE announcements finds.

    :param search: the address of the search, as :func:`cve_search` gives it
    :return: how many different CVEs the announcements found are about
    :raises urllib.error.URLError: when lore cannot be reached or refuses
    :raises ValueError: when a page of results is larger than MAX_FEED_BYTES
    """
    found = set()
    for offset in itertools.count(0, CVE_PAGE):
        request = urllib.request.Request(
            f"{search}&x=A&o={offset}", headers={"User-Agent": USER_AGENT}
        )
        try:
            body, _ = download(request)
        except urllib.error.HTTPError as error:
            if error.code == 404:  # lore's answer to a page without results
                break
            raise
        entries = parse_feed(body)
        for entry in entries:
            found.update(re.findall(r"CVE-\d+-\d+", entry.get("title", "")))
        if len(entries) < CVE_PAGE:
            break
    return len(found)


def update_cve_counts(store: dict) -> None:
    """
    Count the CVEs fixed in the mainline cycles of the status box.

    When lore cannot be read, the count of the last build stays.

    :param store: the archive, changed in place
    """
    previous = store.get("cves") or {}
    counts = {}
    for cycle in cve_cycles(store.get("status") or {}):
        label = f"  {'cves ' + cycle:<14}"
        try:
            counts[cycle] = count_cves(cve_search(cycle))
        except Exception as error:  # noqa: BLE001 - a missing count must not stop the build
            print(f"{label} FAILED: {type(error).__name__}: {error}", file=sys.stderr)
            if cycle in previous:
                counts[cycle] = previous[cycle]
            continue
        print(f"{label} {counts[cycle]:>4} CVEs fixed")
    store["cves"] = counts


def relevance(title: str, summary: str, major: int, deep: bool = False) -> float:
    """
    Score how much an entry is about the kernel.

    The score is compared with config.SELECT_SCORE and config.FILTER_SCORE; the
    rules are explained in config.py.

    :param title: the entry's title
    :param summary: the entry's summary
    :param major: the major version of the current mainline kernel
    :param deep: the source's summaries can select a story on their own
    :return: the score
    """
    versions = kernel_versions(title, major)
    title_score = 3 * (count_matches(STRONG, title) + (1 if versions else 0))
    title_score += count_matches(WEAK, title)

    strong_weight, weak_weight = (2, 1) if deep else (1, 0.5)
    summary_score = strong_weight * min(3, count_matches(STRONG, summary))
    summary_score += weak_weight * min(2, count_matches(WEAK, summary))

    # A word such as "Ubuntu" counts against the entry, less so when the title
    # is clearly about a kernel.
    if versions:
        penalty = 0
    elif re.search(r"(?<!\w)kernels?(?!\w)", title, re.IGNORECASE):
        penalty = 1.5
    else:
        penalty = 2.5

    score = title_score + summary_score - penalty * count_matches(NEGATIVE, title)
    if not title_score and not deep:
        # A summary alone does not select a story.
        score = min(score, config.SELECT_SCORE - 0.5)
    return score


def pick_topics(story: dict, source: dict, major: int) -> list[str]:
    """
    List the topics of a story: every topic with a keyword in it.

    The one with the most keyword hits comes first; title hits count three times.

    :param story: the story
    :param source: the source it comes from
    :param major: the major version of the current mainline kernel
    :return: the ids of the topics, at least one
    """
    title, summary = story["title"], story.get("summary", "")
    scores = {
        topic_id: 3 * count_matches(patterns, title) + count_matches(patterns, summary)
        for topic_id, patterns in TOPIC_KEYWORDS
    }
    found = [topic_id for topic_id in scores if scores[topic_id]]
    found.sort(key=lambda topic_id: -scores[topic_id])

    names_a_release = kernel_versions(title, major) and RELEASE_WORDS.search(title)
    if RELEASE_TITLE.search(title) or names_a_release:
        return ["releases", *found]
    if found:
        return found

    for topic_id, patterns in TOPIC_SOFT_KEYWORDS:
        if count_matches(patterns, title + " " + summary):
            return [topic_id]
    return [source.get("topic") or config.DEFAULT_TOPIC]


def is_dont_miss(story: dict, source: dict) -> bool:
    """
    Tell whether one of the config.HOT rules applies to a story.

    :param story: the story
    :param source: the source it comes from
    :return: True when a rule applies
    """
    return any(
        rule.get("source", source["name"]) == source["name"]
        and re.search(rule.get("title", ""), story["title"], re.IGNORECASE)
        and story.get("points", 0) >= rule.get("min_points", 0)
        for rule in config.HOT
    )


def rate(story: dict, source: dict, major: int) -> int | None:
    """
    Decide how much a story matters.

    :param story: the story
    :param source: the source it comes from
    :param major: the major version of the current mainline kernel
    :return: DONT_MISS, SELECTED or FILTERED; None when the story is not wanted
    """
    require = source.get("require")
    if require and not re.search(
        require, f"{story['title']} {story.get('summary', '')}", re.IGNORECASE
    ):
        return None
    mode = source.get("rate", "keywords")
    if mode == "selected":
        rating = SELECTED
    elif mode == "filtered":
        rating = FILTERED
    else:
        score = relevance(
            story["title"], story.get("summary", ""), major, source.get("deep", False)
        )
        if score >= config.SELECT_SCORE:
            rating = SELECTED
        elif score >= config.FILTER_SCORE or source.get("nomatch") == "filtered":
            rating = FILTERED
        else:
            return None

    if rating == SELECTED and is_dont_miss(story, source):
        rating = DONT_MISS
    return rating


def classify(story: dict, major: int) -> bool:
    """
    Fill in the rating and the topics of a story.

    :param story: the story, changed in place
    :param major: the major version of the current mainline kernel
    :return: False when the story is not wanted
    """
    source = SOURCES.get(story["source"])
    if not source:
        return False
    if story.get("version"):
        is_mainline = re.fullmatch(r"\d+\.\d+", story["version"])
        story["rating"] = DONT_MISS if is_mainline else SELECTED
        story["topics"] = ["releases"]
        return True
    rating = rate(story, source, major)
    if rating is None:
        return False
    story["rating"] = rating
    story["topics"] = pick_topics(story, source, major)
    return True


def expired(story: dict, now: int) -> bool:
    """
    Tell whether a story is too old to keep.

    :param story: a rated story
    :param now: the time of this run, as a Unix timestamp
    :return: True when the story is past the retention time of its rating
    """
    if story["rating"] == FILTERED:
        days = config.KEEP_FILTERED_DAYS
    else:
        days = config.KEEP_SELECTED_DAYS
    return now - story["published"] > days * DAY


def wanted(story: dict, major: int, now: int) -> bool:
    """
    Tell whether a feed entry would survive on the site.

    Decided on a copy: the archive keeps entries as the feed gave them, and
    rates them again on every build.

    :param story: the story, left unchanged
    :param major: the major version of the current mainline kernel
    :param now: the time of this run, as a Unix timestamp
    :return: True when the story is wanted and not expired
    """
    probe = dict(story)
    return classify(probe, major) and not expired(probe, now)


def merge_release_coverage(stories: list[dict], major: int) -> list[dict]:
    """
    Fold the press coverage of a release into the kernel.org story for it.

    "Linux 7.4-rc7 released" from a news site becomes an extra link, and its
    summary replaces the generic one of the kernel.org story.

    :param stories: the stories, newest first; release stories are changed in place
    :param major: the major version of the current mainline kernel
    :return: the stories without the press coverage that was folded in
    """
    release_by_version = {s["version"]: s for s in stories if s.get("version")}
    with_press_summary = set()
    kept = []
    for story in stories:
        release = _release_covered_by(story, release_by_version, major)
        if not release:
            kept.append(story)
            continue
        release["refs"] = merge_refs(release["refs"], story["refs"])
        if story.get("summary") and release["id"] not in with_press_summary:
            release["summary"] = story["summary"]
            with_press_summary.add(release["id"])
        release["added"] = max(release["added"], story["added"])
    return kept


def _release_covered_by(
    story: dict, release_by_version: dict, major: int
) -> dict | None:
    """
    Find the kernel.org release story that a press story announces.

    :param story: the story to look at
    :param release_by_version: the release stories, by kernel version
    :param major: the major version of the current mainline kernel
    :return: the release story, or None when the story does not announce one
    """
    if story.get("version") or story["topics"][0] != "releases":
        return None
    if SOURCES[story["source"]]["type"] not in ("press", "community"):
        return None
    versions = kernel_versions(story["title"], major)
    if len(versions) != 1:
        return None
    if not (RELEASE_WORDS.search(story["title"]) or "-rc" in versions[0]):
        return None
    release = release_by_version.get(versions[0])
    if release and abs(release["published"] - story["published"]) > 5 * DAY:
        return None
    return release


# --- The archive: news.json keeps what the feeds no longer list. It lives in the
# repository, so every build starts from what the last one stored, and a copy is
# published with the site for readers who want the data.
# What a newer copy of the same entry may change in the stored one.
REFRESHED_FIELDS = (
    "title",
    "summary",
    "points",
    "comments",
    "version",
    "url",
)


def load_store(path: Path) -> dict:
    """
    Read the archive.

    :param path: the archive file
    :return: its content, or an empty archive when there is no file
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"stories": {}, "cache": {}, "status": {}}


def write_atomic(path: Path, content: bytes) -> None:
    """
    Replace a file in one step: readers get the old one or the new one, never half.

    :param path: the file to write
    :param content: its new content
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def save_store(store: dict, *paths: Path) -> None:
    """
    Write the archive to every path given: the one in the repository and the
    copy published with the site.

    :param store: the archive, as :func:`load_store` returns it
    :param paths: the files to write
    """
    content = json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True).encode()
    for path in paths:
        write_atomic(path, content)


def upsert(stories: dict, new: dict, now: int) -> bool:
    """
    Add a story to the archive or update the one already there.

    :param stories: the archived stories, by id
    :param new: the story as its feed lists it now
    :param now: the time of this run, as a Unix timestamp
    :return: True when the story was not known before
    """
    current = stories.get(new["id"])
    if not current:
        new["added"] = now
        stories[new["id"]] = new
        return True

    if current["source"] == new["source"]:
        for field in REFRESHED_FIELDS:
            if field in new:
                current[field] = new[field]
        if new.get("paywalled"):
            current["paywalled"] = 1
        else:
            current.pop("paywalled", None)
        if new.get("version"):
            current["refs"] = new["refs"]
        return False

    current_is_secondary = SOURCES.get(current["source"], {}).get("secondary")
    if current_is_secondary and not SOURCES[new["source"]].get("secondary"):
        # A discussion site found it first; the publisher's own entry becomes the headline.
        new["added"] = current["added"]
        new["refs"] = merge_refs(new["refs"], current["refs"])
        new["points"] = current.get("points", 0)
        stories[new["id"]] = new
    else:
        current["refs"] = merge_refs(current["refs"], new["refs"])
        if "points" in new:
            current["points"] = new["points"]
    return False


def mainline_major(store: dict) -> int:
    """
    Give the major version of the current mainline kernel.

    :param store: the archive
    :return: the version as last read from kernel.org; 7 when it was never read
    """
    mainline = (store.get("status") or {}).get("mainline") or {}
    match = re.match(r"(\d+)\.", mainline.get("version", ""))
    return int(match.group(1)) if match else 7


def collect(store: dict, now: int, full: bool) -> int:
    """
    Fetch every source in parallel and fold what they list into the archive.

    :param store: the archive, changed in place
    :param now: the time of this run, as a Unix timestamp
    :param full: ignore HTTP caching and read every feed again
    :return: how many sources answered
    """
    cache = store.setdefault("cache", {})
    stories = store.setdefault("stories", {})
    answered = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        downloads = [
            (source, pool.submit(fetch, source, cache, full))
            for source in config.SOURCES
        ]
        # Handled in config order: kernel.org comes first and tells which
        # versions are current.
        for source, download in downloads:
            label = f"  {source['id']:<14}"
            try:
                body, cache_entry = download.result()
                if body is None:
                    print(f"{label} not modified")
                    answered += 1
                    continue
                if source.get("kind") == "releases":
                    found, status = stories_from_releases(json.loads(body))
                    if status.get("mainline"):
                        store["status"] = status
                    listed = len(found)
                else:
                    entries = parse_feed(body)
                    listed = len(entries)
                    found = [story_from_entry(source, entry, now) for entry in entries]
                    found = [story for story in found if story]
                major = mainline_major(store)
                found = [story for story in found if wanted(story, major, now)]
                new = sum(upsert(stories, story, now) for story in found)
                cache[source["id"]] = cache_entry
                answered += 1
                print(
                    f"{label} {listed:>4} entries, {len(found):>3} kept, {new:>3} new"
                )
            except Exception as error:  # noqa: BLE001 - one broken feed must not stop the build
                print(
                    f"{label} FAILED: {type(error).__name__}: {error}", file=sys.stderr
                )
    if answered:
        store["fetched"] = now
    return answered


# --- Rendering the site
def select_stories(store: dict, now: int) -> list[dict]:
    """
    Choose the stories the page shows.

    Every archived entry is rated again, so a change to the rules applies to
    old stories too. Entries that are no longer wanted leave the archive.

    :param store: the archive, changed in place
    :param now: the time of this run, as a Unix timestamp
    :return: the stories, newest first
    """
    major = mainline_major(store)
    archive = store["stories"]
    stories = []
    for story_key in list(archive):
        story = dict(archive[story_key])
        if not classify(story, major) or expired(story, now):
            del archive[story_key]
            continue
        stories.append(story)
    stories.sort(key=lambda story: (-story["published"], story["id"]))
    stories = merge_release_coverage(stories, major)
    # After the merge: the points line of a submission that announced a release
    # must not take the place of the summary of the release.
    for story in stories:
        if story["source"] == "hacker-news":
            story["summary"] = (
                f"{story.get('points', 0)} points and {story.get('comments', 0)} "
                f"comments on Hacker News when last collected."
            )
    return stories


def page_data(stories: list[dict], store: dict, now: int, updated: int) -> dict:
    """
    Gather everything the page's script needs.

    :param stories: the stories to show
    :param store: the archive, for the kernel.org status
    :param now: the time of this run, as a Unix timestamp
    :param updated: when the feeds were last read, as a Unix timestamp
    :return: the data, embedded in the page as JSON
    """
    page_stories = []
    for story in stories:
        page_story = {
            "id": story["id"],
            "title": story["title"],
            "url": story["url"],
            "published": story["published"],
            "added": story["added"],
            "summary": story.get("summary", ""),
            "source": story["source"],
            "type": SOURCES[story["source"]]["type"],
            "topics": story["topics"],
            "rating": story["rating"],
            "refs": story["refs"],
        }
        if story.get("paywalled"):
            page_story["paywalled"] = 1
        page_stories.append(page_story)

    status = dict(store.get("status") or {})
    if status.get("mainline"):
        status["cycle"] = development_cycle(status, now)
        counts = store.get("cves") or {}
        cves = [
            {"cycle": cycle, "count": counts[cycle], "url": cve_search(cycle)}
            for cycle in cve_cycles(status)
            if cycle in counts
        ]
        if cves:
            status["mainline"] = status["mainline"] | {"cves": cves}

    return {
        "updated": updated,
        "stories": page_stories,
        "types": config.TYPES,
        "topics": [
            {"id": topic["id"], "label": topic["label"], "icon": topic["icon"]}
            for topic in config.TOPICS
        ],
        "sources": [
            {"id": key, "label": source["name"], "home": source.get("home", "")}
            for key, source in SOURCES.items()
        ],
        "status": status,
    }


def json_for_script(data: dict) -> str:
    """
    Write data as JSON that is safe inside a ``<script>`` element.

    :param data: the data
    :return: the JSON, with nothing in it that could end the element
    """
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("</", "<\\/").replace("<!--", "\\u003c!--")


def noscript_list(selected: list[dict]) -> str:
    """
    List the latest stories as plain HTML, for readers without JavaScript.

    :param selected: the selected stories, newest first
    :return: one ``<li>`` per story
    """
    rows = []
    for story in selected[:80]:
        day = utc(story["published"]).strftime("%-d %b")
        rows.append(
            f"<li><time>{day}</time> "
            f'<a href="{html.escape(story["url"])}">{html.escape(story["title"])}</a> '
            f"<span>{html.escape(SOURCES[story['source']]['name'])}</span></li>"
        )
    return "\n".join(rows)


def changelog_html() -> str:
    """
    Turn changelog.json, which has one text per day, into the Changelog tab.

    :return: one block per day, in the order of the file
    """
    blocks = []
    for day, text in json.loads(CHANGELOG.read_text(encoding="utf-8")).items():
        label = dt.date.fromisoformat(day).strftime("%-d %B %Y")
        blocks.append(
            f'<div class="cl"><h3><time datetime="{day}">{label}</time></h3>'
            f"<p>{html.escape(text)}</p></div>"
        )
    return "\n".join(blocks)


def atom_feed(selected: list[dict], updated: int) -> str:
    """
    Write the latest stories as an Atom feed.

    :param selected: the selected stories, newest first
    :param updated: when the feeds were last read, as a Unix timestamp
    :return: the feed document
    """

    def iso(timestamp: int) -> str:
        """
        Write a date the way Atom wants it.

        :param timestamp: a Unix timestamp
        :return: the date, such as ``2026-12-18T14:27:33Z``
        """
        return utc(timestamp).strftime("%Y-%m-%dT%H:%M:%SZ")

    escape = html.escape
    site = escape(config.SITE_URL)
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"<title>{escape(config.SITE_TITLE)}</title>",
        f'<link href="{site}"/>',
        f'<link rel="self" href="{site}feed.xml"/>',
        f"<id>{site}</id>",
        f"<updated>{iso(updated)}</updated>",
    ]
    for story in selected[:60]:
        author = SOURCES[story["source"]]["name"]
        lines.append(
            f"<entry><title>{escape(story['title'])}</title>"
            f'<link href="{escape(story["url"])}"/>'
            f"<id>{site}#n-{story['id']}</id>"
            f"<updated>{iso(story['published'])}</updated>"
            f"<author><name>{escape(author)}</name></author>"
            f"<summary>{escape(story.get('summary', ''))}</summary></entry>"
        )
    lines.append("</feed>")
    return "\n".join(lines) + "\n"


def page_template() -> str:
    """
    Join the three files of template/ into one page.

    :return: the markup with its styles and its script put in place
    """

    def part(name: str) -> str:
        """
        Read one file of template/.

        :param name: the file's name
        :return: its content without the final line break
        """
        return (TEMPLATE / name).read_text(encoding="utf-8").rstrip("\n")

    page = part("page.html")
    page = page.replace("@@STYLE@@", part("style.css"))
    page = page.replace("@@SCRIPT@@", part("app.js"))
    return page + "\n"


def render(store: dict, out: Path, now: int) -> int:
    """
    Write the site.

    :param store: the archive
    :param out: the folder to write to
    :param now: the time of this run, as a Unix timestamp
    :return: how many stories the site shows
    """
    stories = select_stories(store, now)
    selected = [story for story in stories if story["rating"] >= SELECTED]
    # A build without fetching does not make the news any newer.
    updated = store.get("fetched", now)

    title = html.escape(config.SITE_TITLE)
    # The page shows the ending of the name in a quieter tone.
    name, dot, ending = title.partition(".")
    brand = f"{name}<span>{dot}{ending}</span>" if dot else name

    page = page_template()
    page = page.replace("@@BRAND@@", brand)
    page = page.replace("@@TITLE@@", title)
    page = page.replace("@@URL@@", html.escape(config.SITE_URL))
    page = page.replace("@@NOSCRIPT@@", noscript_list(selected))
    page = page.replace("@@CHANGELOG@@", changelog_html())
    # The data goes in last, so nothing in it can be mistaken for a placeholder.
    data = page_data(stories, store, now, updated)
    page = page.replace("@@DATA@@", json_for_script(data))

    # Everything is rendered before anything is written: an error leaves no
    # half-built site.
    files = {out / "index.html": page.encode()}
    for static_file in sorted(STATIC.glob("*")):
        if static_file.is_file():
            files[out / static_file.name] = static_file.read_bytes()
    files[out / "feed.xml"] = atom_feed(selected, updated).encode()
    # Written last: open pages watch this file to notice newer stories.
    files[out / "build.json"] = json.dumps({"updated": updated}).encode()

    for path, content in files.items():
        write_atomic(path, content)
    return len(stories)


# --- Command line
def serve(folder: str, address: str, port: int) -> None:
    """
    Serve the built site, for a look at it on this machine.

    :param folder: the folder to serve
    :param address: the address to listen on
    :param port: the port to listen on
    """
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
    with http.server.ThreadingHTTPServer((address, port), handler) as server:
        print(f"Serving on http://{address}:{port}/  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def parse_arguments() -> argparse.Namespace:
    """
    Read the command line.

    :return: the options given
    """
    parser = argparse.ArgumentParser(
        description=f"Build the {config.SITE_TITLE} static site."
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not fetch, rebuild from archive/news.json",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="ignore HTTP caching and re-read every feed",
    )
    parser.add_argument(
        "--out",
        default=str(ROOT / "public"),
        help="output directory (default: public/)",
    )
    parser.add_argument(
        "--serve",
        nargs="?",
        const=8000,
        type=int,
        metavar="PORT",
        help="after building, serve the site (port 8000 unless given)",
    )
    parser.add_argument(
        "--bind",
        default="127.0.0.1",
        metavar="ADDR",
        help="address to serve on; 0.0.0.0 makes it reachable from other devices "
        "on your network",
    )
    return parser.parse_args()


def main() -> int:
    """
    Run the build.

    :return: the exit status: 0, or 1 when no source could be read
    """
    arguments = parse_arguments()
    now = int(time.time())
    out = Path(arguments.out)
    store = load_store(ARCHIVE)

    if not arguments.offline:
        print(f"Fetching {len(config.SOURCES)} sources")
        if not collect(store, now, arguments.full):
            print("No source could be read: nothing was built.", file=sys.stderr)
            return 1
        update_cve_counts(store)

    shown = render(store, out, now)
    save_store(store, ARCHIVE, out / "news.json")
    stored = len(store["stories"])
    print(f"Built {arguments.out}/ with {shown} stories ({stored} stored)")

    if arguments.serve:
        serve(arguments.out, arguments.bind, arguments.serve)
    return 0


if __name__ == "__main__":
    sys.exit(main())
