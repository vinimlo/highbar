"""Every page of the site says what it is about, in words of its own.

The front matter's ``description`` is what a search result and a link preview show. A
page without one falls back to the site's, the same text on every such page, and the
build says nothing about it. The home page is the one the site's own text describes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

SITE = Path(__file__).resolve().parents[2] / "site"
HOME = SITE / "index.md"
# Where the home page's description is written, as the site's own.
CONFIG = SITE / ".vitepress" / "config.ts"
PAGES = sorted(p for p in SITE.rglob("*.md") if "node_modules" not in p.parts and p != HOME)
# Past about this many characters, a search result cuts the sentence.
MAX_LENGTH = 160


def _description(page: Path) -> str:
    """The front matter's description, or "" when the page has none."""
    lines = page.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return ""
    data: Any = yaml.safe_load("\n".join(lines[1 : lines.index("---", 1)]))
    value = data.get("description") if isinstance(data, dict) else None
    return value.strip() if isinstance(value, str) else ""


def test_every_page_has_a_description_that_fits() -> None:
    assert PAGES, f"no page found under {SITE}"
    problems: list[str] = []
    for page in PAGES:
        name, length = page.relative_to(SITE), len(_description(page))
        if length == 0:
            problems.append(f"{name} has no description in its front matter")
        elif length > MAX_LENGTH:
            problems.append(f"{name} has a description of {length} characters, over {MAX_LENGTH}")
    assert not problems, "\n".join(problems)


def test_no_two_pages_share_a_description() -> None:
    pages: dict[str, list[str]] = {}
    for page in PAGES:
        if text := _description(page):
            pages.setdefault(text.casefold(), []).append(str(page.relative_to(SITE)))
    shared = [" and ".join(names) for names in pages.values() if len(names) > 1]
    assert not shared, f"these pages have the same description: {'; '.join(shared)}"


def test_no_page_repeats_the_home_page() -> None:
    config = CONFIG.read_text(encoding="utf-8")
    copies = [
        str(page.relative_to(SITE))
        for page in PAGES
        if (text := _description(page)) and text.casefold() in config.casefold()
    ]
    assert not copies, f"these pages have the home page's description: {', '.join(copies)}"
