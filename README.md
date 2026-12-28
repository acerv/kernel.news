# kernel.news

Linux kernel news from around the world, on one page, filterable by topic and
source. Live at [knews.dev](https://knews.dev/).

![kernel.news](.github/screenshot.png)

## Run it

    python3 build.py --serve        # fetch, build, open http://127.0.0.1:8000

| Command                           | What it does                                                             |
| --------------------------------- | ------------------------------------------------------------------------ |
| `python3 build.py`                | Fetch the feeds and write `public/`                                      |
| `python3 build.py --offline`      | Rebuild `public/` from the archive (after editing rules or the template) |
| `python3 build.py --full`         | Ignore HTTP caching and re-read every feed                               |
| `python3 build.py --serve [PORT]` | Build, then serve `public/` locally                                      |

Needs Python 3.11 or later and uses only the standard library, with no external
dependencies. `public/` is the whole site and works on any static host. Feeds
only list recent entries, so the build adds them to the archive in
`archive/news.json`, which is kept in the repository: the scheduled update
commits what each run added. The build also publishes a copy of it as
`public/news.json`. Delete the file to start a new archive.

## Files

| File                           | Role                                                                                           |
| ------------------------------ | ---------------------------------------------------------------------------------------------- |
| `config.py`                    | Sources, topics and their keywords, relevance rules, retention                                 |
| `template/`                    | The page in three parts, joined into one file by the build: `page.html`, `style.css`, `app.js` |
| `changelog.json`               | What changed for the readers, shown in the About window of the site                            |
| `build.py`                     | Fetch, classify, merge, render                                                                 |
| `test_build.py`                | The tests of the build and of the sorting rules                                                |
| `archive/news.json`            | The archive of stories that the next build starts from, committed by the update                |
| `public/`                      | The site (generated), with a copy of the archive as `news.json`                                |
| `static/`                      | Copied into the site as they are: the 404 page, the icons and the link preview image           |
| `.github/workflows/update.yml` | The scheduled update                                                                           |
| `.github/workflows/static.yml` | The tests and the formatting, linting and type checks                                          |
| `wrangler.jsonc`               | Serves `public/`, with the 404 page for unknown addresses                                      |

## Changelog

When a change is worth telling the readers, describe it in `changelog.json`: one
text per day, newest day first.

```json
{
  "2026-12-31": "What changed for the readers.",
  "2026-12-19": "What changed before that."
}
```

## Tests

    python3 -m unittest

They need no network. Run them after editing the keywords in `config.py`: a new
keyword can move stories that were sorted well before.

Static analysis in `.github/workflows/static.yml` also checks formatting,
linting and types:

    ruff format --check
    ruff check
    pyright

## How stories are sorted

There is no language model and nobody rates stories by hand. Every entry gets a
relevance score from the keyword lists in `config.py`:

- **selected**: clearly about the kernel
- **don't miss**: mainline releases, LWN merge-window articles, security holes,
  stories with 400 points on Hacker News
- **filtered**: individual CVEs, weak matches. Kept, but hidden until the reader
  turns on "Show filtered"
- everything else from the general-interest feeds is dropped

Topics are assigned the same way, and a story can have several. Keywords get
things wrong now and then; fix a misfire by editing the lists and running
`python3 build.py --offline`. Entries that were dropped are not stored, so use
`--full` to give them a second chance.

Press coverage of a release ("Linux 7.4-rc7 released") is folded into the
kernel.org item for that version, as extra links.

The status box at the top is read from `kernel.org/releases.json`. The dates it
expects are estimates from the usual rhythm: two weeks of merge window, then
seven weekly release candidates. Its count of CVEs is a search of the
linux-cve-announce archive on lore for the announcements whose fix is in a
release candidate or the release of the current mainline cycle. CVEs are
announced days or weeks after their fix, so the count starts from zero at rc1
and goes on growing after the release: until then, the count of the previous
cycle is shown next to it.

## Adding a source

Append an entry to `SOURCES` in `config.py` with an RSS or Atom URL:

```python
{
    "id": "example",
    "name": "Example Blog",
    "home": "https://example.org/",
    "url": "https://example.org/feed.xml",
    "type": "blog",
    "nomatch": "filtered",
}
```

`"rate": "selected"` keeps everything from a source that only writes about the
kernel; the default scores each entry by keywords. Optional fields (`topic`,
`drop`, `require`, `deep`) are documented in the comment above `SOURCES` in
`config.py`.

## In the browser

Favourites, saved filters and settings live in `localStorage` and are sent
nowhere. Filters are mirrored in the URL, so a filtered view can be shared as a
link. Without JavaScript the page shows a plain list of the latest selected
stories; `feed.xml` carries the same selection as an Atom feed.

## Contributing

Found a story under the wrong topic, or know a source worth adding? Open an
[issue](https://github.com/acerv/kernel.news/issues) or a pull request. Run the
tests and static checks above before opening a pull request.

## Licence

The code is released under the GNU General Public License, version 2 only: see
`LICENSE`. The stories in `archive/` belong to their publishers.

## Thanks

Inspired by [Enkk's Osservatorio AI](https://enkk.me/aio/).
