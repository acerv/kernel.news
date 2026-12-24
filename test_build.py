"""
Tests for build.py and for the sorting rules of config.py.

    python3 -m unittest

Nothing is downloaded and the archive is not touched.
"""

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

import build

MAJOR = 7  # the mainline kernel is 7.x in these tests
NOW = 1_797_638_400  # 19 December 2026, midnight UTC


def make_story(title: str, source: str = "phoronix", **fields: object) -> dict:
    """
    Make a story as the archive stores it.

    :param title: the title
    :param source: the key of the source
    :param fields: more fields, or other values for the usual ones
    :return: the story
    """
    url = f"https://example.org/{build.slug(title)}"
    story = {
        "id": build.story_id(url),
        "source": source,
        "title": title,
        "url": url,
        "published": NOW,
        "added": NOW,
        "summary": "",
        "refs": [[source, url]],
    }
    return story | fields


def classified(title: str, source: str = "phoronix", **fields: object) -> dict | None:
    """
    Run the sorting rules on a story.

    :param title: the title
    :param source: the key of the source
    :param fields: more fields of the story
    :return: the story with its rating and topics, or None when it is not wanted
    """
    story = make_story(title, source, **fields)
    return story if build.classify(story, MAJOR) else None


class Feeds(unittest.TestCase):
    """
    Reading what the sources publish.
    """

    def test_rss(self) -> None:
        """
        An RSS entry keeps its link, its date and its full content.
        """
        feed = b"""<rss version="2.0"
            xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
            <title>The feed</title>
            <item>
              <title>New &amp;amp; fast</title>
              <link>https://example.org/a</link>
              <pubDate>Fri, 18 Dec 2026 14:00:00 +0000</pubDate>
              <description>&lt;p&gt;Short&lt;/p&gt;</description>
              <content:encoded>&lt;p&gt;Long&lt;/p&gt;</content:encoded>
            </item></channel></rss>"""
        self.assertEqual(
            build.parse_feed(feed),
            [
                {
                    "title": "New &amp; fast",
                    "link": "https://example.org/a",
                    "date": "Fri, 18 Dec 2026 14:00:00 +0000",
                    "summary": "<p>Short</p>",
                    "content": "<p>Long</p>",
                }
            ],
        )

    def test_atom(self) -> None:
        """
        An Atom entry uses the article's link, the first date and literal text.
        """
        feed = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <title>INFO: &lt;TASK&gt; hung</title>
            <link rel="self" href="https://example.org/a.xml"/>
            <link href="https://example.org/a"/>
            <updated>2026-12-18T15:00:00Z</updated>
            <published>2026-12-18T14:00:00Z</published>
            </entry></feed>"""
        [entry] = build.parse_feed(feed)
        self.assertEqual(entry["link"], "https://example.org/a")
        self.assertEqual(entry["date"], "2026-12-18T14:00:00Z")
        self.assertEqual(build.plain_text(entry["title"]), "INFO: <TASK> hung")

    def test_dates(self) -> None:
        """
        Both date formats give the same time, and other text gives none.
        """
        for text in (
            "Sat, 19 Dec 2026 01:00:00 +0100",
            "2026-12-19T00:00:00Z",
            "2026-12-19T00:00:00",
        ):
            with self.subTest(text):
                self.assertEqual(build.parse_date(text), NOW)
        self.assertIsNone(build.parse_date("yesterday"))

    def test_links(self) -> None:
        """
        Links lose what does not identify the article, and only web links pass.
        """
        self.assertEqual(
            build.clean_url("https://Example.org/a?id=1&utm_source=rss#top"),
            "https://example.org/a?id=1",
        )
        self.assertIsNone(build.clean_url("javascript:alert(1)"))
        self.assertEqual(
            build.url_key("http://www.example.org/a/"),
            build.url_key("https://example.org/a"),
        )

    def test_paywalled_article(self) -> None:
        """
        The "[$]" of LWN becomes a mark on the story.
        """
        entry = {"title": "[$] A look at folios", "link": "https://lwn.net/1/"}
        story = build.story_from_entry(build.SOURCES["lwn-net"], entry, NOW)
        assert story is not None
        self.assertEqual(story["title"], "A look at folios")
        self.assertEqual(story["paywalled"], 1)


class Text(unittest.TestCase):
    """
    Cutting a text to the room the page has for it.
    """

    def test_shorten(self) -> None:
        """
        A summary ends at a sentence near the limit, at a word, or at the limit.
        """
        self.assertEqual(build.shorten("y" * 200 + ". " + "z" * 200), "y" * 200 + ".")
        self.assertEqual(build.shorten("x" * 300), "x" * 259 + "…")
        one_word = build.shorten("a" * 10 + " " + "b" * 400)
        self.assertEqual(one_word, "a" * 10 + " " + "b" * 248 + "…")
        self.assertLessEqual(len(build.shorten("word " * 200)), 260)


class Versions(unittest.TestCase):
    """
    Finding kernel versions in a text.
    """

    def test_kernel_versions(self) -> None:
        """
        Kernel versions are found, those of distributions and others are not.
        """
        for text, versions in {
            "Linux 7.4-rc7 released": ["7.4-rc7"],
            "Kernel prepatch 7.4-rc7": ["7.4-rc7"],
            "The 7.3.9 stable kernel": ["7.3.9"],
            "Linux 7.3 and Linux 7.4, then Linux 7.3 again": ["7.3", "7.4"],
            "Alpine Linux 7.4 released": [],
            "Linux 2.6 memories": [],
            "Firefox 7.4 released": [],
        }.items():
            with self.subTest(text):
                self.assertEqual(build.kernel_versions(text, MAJOR), versions)


class Sorting(unittest.TestCase):
    """
    The keyword rules. A failure here may be a side effect of a new keyword.
    """

    def test_ratings(self) -> None:
        """
        Each title gets the rating a reader would expect.
        """
        for title, source, rating in (
            ("Linux 7.4-rc7 Released", "phoronix", build.SELECTED),
            ("BPF verifier gets faster", "phoronix", build.SELECTED),
            ("The 7.4 merge window opens", "lwn-net", build.DONT_MISS),
            (
                "Working exploit for a Linux kernel flaw made public",
                "linux-magazine",
                build.DONT_MISS,
            ),
            (
                "CVE-2026-1: KVM: fix a vulnerability",
                "linux-cve-announce",
                build.FILTERED,
            ),
        ):
            with self.subTest(title):
                story = classified(title, source)
                assert story is not None
                self.assertEqual(story["rating"], rating)

    def test_unrelated_stories_are_dropped(self) -> None:
        """
        News about distributions and applications is not kernel news.
        """
        for title in (
            "Ubuntu 26.10 Released With GNOME 51",
            "Firefox 150 is out",
            "Best laptops of 2026",
        ):
            with self.subTest(title):
                self.assertIsNone(classified(title))

    def test_source_require(self) -> None:
        """
        A general security source keeps Linux kernel stories and drops other platforms.
        """
        story = classified(
            "Google Finds New Way to Trigger Critical Linux Kernel Flaw",
            "the-hacker-news",
        )
        assert story is not None
        self.assertEqual(story["rating"], build.DONT_MISS)
        for title in (
            "Apple Patches iPhone Zero-Day Vulnerability",
            "Microsoft Patches Windows Kernel Zero-Day",
        ):
            with self.subTest(title):
                self.assertIsNone(classified(title, "the-hacker-news"))

    def test_votes(self) -> None:
        """
        Many votes on Hacker News make a kernel story one not to miss.
        """
        title = "Writing a Linux kernel module"
        for points, rating in ((399, build.SELECTED), (400, build.DONT_MISS)):
            with self.subTest(points=points):
                story = classified(title, "hacker-news", points=points)
                assert story is not None
                self.assertEqual(story["rating"], rating)

    def test_topics(self) -> None:
        """
        The main topic of a story comes first.
        """
        for title, topic in {
            "Linux 7.4-rc7 released": "releases",
            "BPF verifier gets faster": "bpf",
            "KVM gains nested virtualization on arm64": "virt",
            "Btrfs and XFS improvements in the Linux kernel": "fs",
        }.items():
            with self.subTest(title):
                story = classified(title)
                assert story is not None
                self.assertEqual(story["topics"][0], topic)


class Releases(unittest.TestCase):
    """
    The kernel.org releases and what is written about them.
    """

    def test_press_coverage_joins_the_release(self) -> None:
        """
        An article that announces a release becomes a link of its story.
        """
        releases = {
            "releases": [
                {
                    "moniker": "mainline",
                    "version": "7.4-rc7",
                    "released": {"timestamp": NOW},
                }
            ]
        }
        [release], status = build.stories_from_releases(releases)
        self.assertEqual(status["mainline"]["version"], "7.4-rc7")
        release["added"] = NOW
        build.classify(release, MAJOR)
        press = classified("Linux 7.4-rc7 released", summary="Seen by the press.")
        other = classified("Linux 7.4 brings faster Btrfs")
        assert press is not None and other is not None

        kept = build.merge_release_coverage([press, other, release], MAJOR)
        self.assertEqual(kept, [other, release])
        self.assertIn(press["refs"][0], release["refs"])
        self.assertEqual(release["summary"], "Seen by the press.")

    def test_hn_points_do_not_replace_the_release_summary(self) -> None:
        """
        A Hacker News submission of a release brings its link, not its vote count.
        """
        [release], status = build.stories_from_releases(
            {
                "releases": [
                    {
                        "moniker": "mainline",
                        "version": "7.4-rc7",
                        "released": {"timestamp": NOW},
                    }
                ]
            }
        )
        summary = release["summary"]
        release["added"] = NOW
        submit = make_story(
            "Linux 7.4-rc7 released", "hacker-news", points=500, comments=90
        )
        store = {
            "stories": {release["id"]: release, submit["id"]: submit},
            "status": status,
        }

        [shown] = build.select_stories(store, NOW)
        self.assertEqual(shown["id"], release["id"])
        self.assertEqual(shown["summary"], summary)
        self.assertIn(submit["refs"][0], shown["refs"])

    def test_development_cycle(self) -> None:
        """
        The expected dates follow from the last mainline release.
        """
        for version, current, note in (
            ("7.4", 0, "rc1 expected around Sat 2 Jan"),
            ("7.4-rc5", 5, "Final release expected around Sat 9 Jan"),
            ("7.4-rc8", 8, "Final release expected around Sat 26 Dec"),
        ):
            with self.subTest(version):
                status = {"mainline": {"version": version, "released": NOW}}
                cycle = build.development_cycle(status, NOW)
                assert cycle is not None
                self.assertEqual(cycle["current"], current)
                self.assertIn(note, cycle["note"])

    def test_cve_search(self) -> None:
        """
        The CVE search looks for fixes in the release candidates and the release.
        """
        query = urllib.parse.unquote_plus(build.cve_search("7.4"))
        self.assertIn('="fixed in 7.4-rc1 with commit" OR ', query)
        self.assertTrue(query.endswith(' OR "fixed in 7.4 with commit"'))

    def test_cve_counts(self) -> None:
        """
        The mainline release shows the CVEs fixed in its cycle, and in the
        previous one while it is a release candidate.
        """
        counts = {"7.3": 3000, "7.4": 3147, "7.5": 12}
        for mainline, stable, shown in (
            ("7.4", ["7.3.10"], [("7.4", 3147)]),
            ("7.5-rc1", ["7.4.1", "7.3.11"], [("7.5", 12), ("7.4", 3147)]),
        ):
            with self.subTest(mainline):
                status = {
                    "mainline": {"version": mainline, "released": NOW},
                    "stable": [{"version": v, "released": NOW} for v in stable],
                }
                store = {"stories": {}, "status": status, "cves": counts}
                data = build.page_data([], store, NOW, NOW)["status"]
                cves = data["mainline"]["cves"]
                self.assertEqual([(c["cycle"], c["count"]) for c in cves], shown)


class Archive(unittest.TestCase):
    """
    What is stored from one build to the next.
    """

    def test_known_story_is_updated(self) -> None:
        """
        A story seen again gets its new title and keeps the day it was added.
        """
        stories: dict = {}
        story = make_story("First title")
        self.assertTrue(build.upsert(stories, dict(story), NOW))
        again = story | {"title": "Better title"}
        self.assertFalse(build.upsert(stories, again, NOW + build.DAY))
        [stored] = stories.values()
        self.assertEqual(stored["title"], "Better title")
        self.assertEqual(stored["added"], NOW)

    def test_publisher_replaces_discussion(self) -> None:
        """
        The publisher's entry takes over from a discussion site that came first.
        """
        stories: dict = {}
        thread = make_story("A story", "hacker-news", points=50)
        build.upsert(stories, thread, NOW)
        build.upsert(stories, make_story("A story"), NOW + build.DAY)
        [stored] = stories.values()
        self.assertEqual(stored["source"], "phoronix")
        self.assertEqual(stored["points"], 50)
        self.assertEqual(stored["added"], NOW)

    def test_retention(self) -> None:
        """
        Filtered stories leave the archive before the selected ones.
        """
        published = NOW - 60 * build.DAY
        for rating, expired in ((build.FILTERED, True), (build.SELECTED, False)):
            with self.subTest(rating=rating):
                story = make_story("A story", rating=rating, published=published)
                self.assertEqual(build.expired(story, NOW), expired)


class Page(unittest.TestCase):
    """
    What ends up in the page.
    """

    def test_data_cannot_close_the_script(self) -> None:
        """
        A title with markup cannot end the script element that holds the data.
        """
        text = build.json_for_script({"title": "</script><!-- x"})
        self.assertNotIn("</", text)
        self.assertNotIn("<!--", text)

    def test_update_time(self) -> None:
        """
        The site tells when the feeds were read, not when it was built.
        """
        fetched = NOW - build.DAY
        with tempfile.TemporaryDirectory() as folder:
            build.render({"stories": {}, "fetched": fetched}, Path(folder), NOW)
            published = json.loads(Path(folder, "build.json").read_text())
            feed = Path(folder, "feed.xml").read_text()
        self.assertEqual(published["updated"], fetched)
        self.assertIn("<updated>2026-12-18T00:00:00Z</updated>", feed)


if __name__ == "__main__":
    unittest.main()
