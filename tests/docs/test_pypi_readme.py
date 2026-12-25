"""The README as PyPI shows it: every link and image in it is a full address.

GitHub reads a path in README.md from the repository. PyPI reads it from
pypi.org/project/highbar/, where there is no such file, so the demo of 0.3.0 was a broken
image there, and a version's page can never be changed after the upload. pyproject.toml
rewrites those paths when the package is built (hatch-fancy-pypi-readme), and this renders
the page with the same tool.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# The tool's stand-in for the version when no package is being built.
TAG = "v42.0"
BLOB = f"https://github.com/vinimlo/highbar/blob/{TAG}/"
RAW = f"https://raw.githubusercontent.com/vinimlo/highbar/{TAG}/"

# Where a Markdown link or image, a reference definition, or an HTML tag points.
_TARGET = re.compile(
    r"""\]\(\s*<?([^)\s>]+)|^\s{0,3}\[[^\]]+\]:\s*<?([^\s>]+)|\b(?:src|srcset|href)=["']([^"']+)""",
    re.MULTILINE,
)


def _targets(text: str) -> list[str]:
    return [next(filter(None, match.groups())) for match in _TARGET.finditer(text)]


@pytest.fixture(scope="module")
def page() -> str:
    done = subprocess.run(
        [sys.executable, "-m", "hatch_fancy_pypi_readme", "pyproject.toml"],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_every_target_on_the_pypi_page_is_a_full_address(page: str) -> None:
    relative = [t for t in _targets(page) if not t.startswith(("https://", "mailto:"))]
    assert not relative, (
        f"broken on pypi.org: {relative}. The substitutions in pyproject.toml "
        "(hatch-fancy-pypi-readme) must turn each into a full address"
    )


def test_an_image_points_at_the_file_and_not_at_its_page(page: str) -> None:
    images = re.findall(r"""!\[[^\]]*\]\(([^)\s]+)|<img[^>]*?\bsrc=["']([^"']+)""", page)
    sources = [markdown or html for markdown, html in images]
    assert f"{RAW}docs/assets/demo.gif" in sources
    assert not [source for source in sources if source.startswith(BLOB)]


def test_the_rewritten_targets_are_files_of_the_repository(page: str) -> None:
    files = [t.removeprefix(BLOB).removeprefix(RAW) for t in _targets(page) if TAG in t]
    assert "docs/assets/demo.gif" in files
    missing = [name for name in files if not (ROOT / name).is_file()]
    assert not missing


def test_only_the_targets_change(page: str) -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert page.replace(BLOB, "").replace(RAW, "").strip() == readme.strip()
