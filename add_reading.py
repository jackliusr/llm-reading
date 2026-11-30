#!/usr/bin/env python3
"""Add a link to the reading-list table in a Markdown file.

The title and publication date are read from the linked page when possible and
can be overridden with --title / --date.  Rows keep the file's format:

    |[Title](https://example.com)|2026-01-31|

and are inserted so the table stays sorted by date, newest first.
"""

import argparse
import html
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

ISO_DATE = "%Y-%m-%d"
INPUT_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)
SEPARATOR_ROW = re.compile(r"^\|?\s*:?-{3,}")
USER_AGENT = "Mozilla/5.0 (compatible; llm-reading-adder/1.0)"
TITLE_META_KEYS = ("citation_title", "og:title", "twitter:title", "dc.title")
DATE_META_KEYS = (
    "citation_online_date",
    "citation_publication_date",
    "citation_date",
    "article:published_time",
    "dcterms.created",
    "dc.date",
    "date",
)


class MetadataParser(HTMLParser):
    """Collect the document title and publication-date candidates."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.titles: dict[str, str] = {}
        self.dates: dict[str, str] = {}
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
            return
        if tag != "meta":
            return
        values = {name.lower(): value or "" for name, value in attrs}
        key = (values.get("name") or values.get("property") or "").lower()
        content = values.get("content", "").strip()
        if not content:
            return
        if key in TITLE_META_KEYS:
            self.titles.setdefault(key, content)
        elif key in DATE_META_KEYS:
            self.dates.setdefault(key, content)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)

    @property
    def page_title(self) -> str:
        return cleanup_title("".join(self._title_parts))


def cleanup_title(title: str) -> str:
    """Collapse whitespace and drop trailing site names from <title> text."""
    title = re.sub(r"\s+", " ", html.unescape(title)).strip()
    for separator in (" | ", " - ", " — ", " :: "):
        head, found, _ = title.partition(separator)
        if found and len(head) >= 15:
            return head.strip()
    return title


def parse_date(value: str) -> datetime | None:
    """Parse an ISO, day-month-year, or RFC-style date; return None if unknown."""
    value = value.strip()
    if not value:
        return None
    candidate = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        pass
    for fmt in INPUT_DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def read_page(url: str, timeout: float) -> tuple[str | None, datetime | None]:
    """Fetch one page and read its title and publication date."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        document = response.read().decode(charset, errors="replace")

    parser = MetadataParser()
    parser.feed(document)

    title = next((parser.titles[key] for key in TITLE_META_KEYS if key in parser.titles), "")
    title = re.sub(r"\s+", " ", html.unescape(title)).strip() or parser.page_title

    date = None
    for key in DATE_META_KEYS:
        date = parse_date(parser.dates.get(key, ""))
        if date is not None:
            break
    return title or None, date


def abstract_url(url: str) -> str | None:
    """Map an arXiv abs/pdf/html link to its abs page, which carries metadata."""
    match = re.search(
        r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(v\d+)?",
        url.strip(),
        re.IGNORECASE,
    )
    if not match:
        return None
    return f"https://arxiv.org/abs/{match.group(1)}{match.group(2) or ''}"


def fetch_metadata(url: str, timeout: float) -> tuple[str | None, datetime | None]:
    """Read title and date from the page, falling back to the arXiv abs page."""
    try:
        title, date = read_page(url, timeout)
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        print(f"warning: could not fetch {url}: {error}", file=sys.stderr)
        title, date = None, None

    fallback = abstract_url(url)
    needs_fallback = title is None or date is None
    if fallback and needs_fallback and fallback.rstrip("/") != url.strip().rstrip("/"):
        try:
            abs_title, abs_date = read_page(fallback, timeout)
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            print(f"warning: could not fetch {fallback}: {error}", file=sys.stderr)
            abs_title, abs_date = None, None
        title = title or abs_title
        date = date or abs_date

    return title, date


def build_row(title: str, url: str, date: str) -> str:
    """Format one table row exactly like the existing reading lists."""
    title = re.sub(r"\s+", " ", title).strip().replace("|", r"\|")
    return f"|[{title}]({url})|{date}|"


def link_key(url: str) -> str:
    """Reduce a link to a comparable key so abs/html/pdf variants match."""
    url = re.sub(r"^https?://", "", url.strip().rstrip("/"), flags=re.IGNORECASE)
    url = re.sub(r"^www\.", "", url, flags=re.IGNORECASE)
    arxiv_id = re.search(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", url, re.IGNORECASE)
    if arxiv_id:
        return f"arxiv:{arxiv_id.group(1)}"
    return re.sub(r"v\d+$", "", url, flags=re.IGNORECASE).lower()


def listed_links(lines: list[str]) -> set[str]:
    """Return the keys of every URL already present in the file."""
    keys: set[str] = set()
    for line in lines:
        for found in re.findall(r"https?://[^\s()<>\[\]|]+", line):
            keys.add(link_key(found))
    return keys


def find_table(lines: list[str], section: str | None) -> tuple[int, int] | None:
    """Return the (first row index, last row index) of a Markdown table."""
    start = 0
    if section is not None:
        pattern = re.compile(re.escape(section), re.IGNORECASE)
        start = next((i for i, line in enumerate(lines) if pattern.search(line)), -1)
        if start < 0:
            return None

    for index in range(start, len(lines) - 1):
        if lines[index].lstrip().startswith("|") and SEPARATOR_ROW.match(lines[index + 1].lstrip()):
            first_row = index + 2
            last_row = first_row - 1
            while last_row + 1 < len(lines) and lines[last_row + 1].lstrip().startswith("|"):
                last_row += 1
            return first_row, last_row
    return None


def row_date(line: str) -> datetime | None:
    """Read the date from the last cell of a table row."""
    cells = [cell for cell in re.split(r"(?<!\\)\|", line.strip()) if cell.strip()]
    return parse_date(cells[-1]) if cells else None


def insert_row(lines: list[str], first_row: int, last_row: int, row: str, date: str) -> int:
    """Insert row before the first older entry so the table stays newest-first."""
    new_date = parse_date(date)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"

    target = last_row + 1
    for index in range(first_row, last_row + 1):
        existing = row_date(lines[index])
        if existing is not None and new_date is not None and existing < new_date:
            target = index
            break

    if not lines[target - 1].endswith(("\n", "\r")):
        lines[target - 1] += newline
    lines.insert(target, row + newline)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Add a link to a Markdown reading-list table, newest entry first."
    )
    parser.add_argument("url", help="link to the paper or article")
    parser.add_argument(
        "-f",
        "--file",
        type=Path,
        default=Path("README.md"),
        help="Markdown file to update (default: README.md)",
    )
    parser.add_argument(
        "--section",
        help="heading text identifying the table, e.g. 'Survey files' (default: first table)",
    )
    parser.add_argument("--title", help="title to use instead of the page title")
    parser.add_argument("--date", help="date to use instead of the page date, e.g. 2026-05-18")
    parser.add_argument("--dry-run", action="store_true", help="show the row without writing")
    parser.add_argument("--timeout", type=float, default=20.0, help="page fetch timeout in seconds")
    args = parser.parse_args()

    title = args.title
    date = parse_date(args.date) if args.date else None
    if args.date and date is None:
        parser.error(f"unrecognized --date value: {args.date}")

    if args.file.suffix.lower() not in {".md", ".markdown"}:
        parser.error(f"not a Markdown file: {args.file}")
    if not args.file.is_file():
        parser.error(f"no such file: {args.file}")

    with args.file.open("r", encoding="utf-8", newline="") as file:
        lines = file.read().splitlines(keepends=True)

    if link_key(args.url) in listed_links(lines):
        print(f"Already listed in {args.file}: {args.url}")
        return

    table = find_table(lines, args.section)
    if table is None:
        where = f" under section {args.section!r}" if args.section else ""
        parser.error(f"no Markdown table found in {args.file}{where}")

    if title is None or date is None:
        page_title, page_date = fetch_metadata(args.url, args.timeout)
        title = title or page_title
        date = date or page_date

    missing = [f"--{name}" for name, value in (("title", title), ("date", date)) if value is None]
    if missing:
        parser.error(f"could not determine title or date; pass {' and '.join(missing)}")

    row = build_row(title, args.url, date.strftime(ISO_DATE))
    index = insert_row(lines, *table, row, date.strftime(ISO_DATE))

    if args.dry_run:
        print(f"{args.file}:{index + 1}: {row}")
        return

    with args.file.open("w", encoding="utf-8", newline="") as file:
        file.write("".join(lines))
    print(f"Added to {args.file}: {row}")


if __name__ == "__main__":
    main()
