#!/usr/bin/env python3
"""Validate the dependency-free landing site's local links."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
SKIP_SCHEMES = {"http", "https", "mailto", "tel", "data"}


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(values["id"] or "")
        for attribute in ("href", "src", "manifest"):
            if values.get(attribute):
                self.links.append((attribute, values[attribute] or ""))


def parse_page(path: Path) -> PageParser:
    parser = PageParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def main() -> int:
    pages = sorted(ROOT.rglob("*.html"))
    parsed = {page.resolve(): parse_page(page) for page in pages}
    problems: list[str] = []

    for page, parser in parsed.items():
        for attribute, raw_link in parser.links:
            link = urlsplit(raw_link)
            if link.scheme in SKIP_SCHEMES or raw_link.startswith("//"):
                continue
            if link.scheme:
                problems.append(f"{page.relative_to(ROOT)}: unsupported URL {raw_link!r}")
                continue

            target = page if not link.path else (page.parent / unquote(link.path)).resolve()
            try:
                target.relative_to(ROOT)
            except ValueError:
                problems.append(f"{page.relative_to(ROOT)}: {attribute} escapes site: {raw_link!r}")
                continue

            if target.is_dir():
                target = target / "index.html"
            if not target.exists():
                problems.append(f"{page.relative_to(ROOT)}: missing target {raw_link!r}")
                continue
            if link.fragment and target.suffix == ".html":
                target_parser = parsed.get(target.resolve())
                if target_parser is None or unquote(link.fragment) not in target_parser.ids:
                    problems.append(
                        f"{page.relative_to(ROOT)}: missing fragment {raw_link!r}"
                    )

    if problems:
        print("Site validation failed:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print(f"Validated {len(pages)} HTML pages and their local links.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
