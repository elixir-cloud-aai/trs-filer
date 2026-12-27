"""Tests of the release notes check (`scripts/release_notes.py`)."""

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/release_notes.py"

# `scripts/` is not a package, so the script is loaded from its file
_spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
assert _spec and _spec.loader
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)

CURATED = """\
The release brings a feature. See the [upgrade
guide](https://example.org/upgrading/).

## Breaking changes

- A breaking change, described
  over two lines (#1, #2)
- Another one, with a lazy
continuation line (#3; #4, #5)

## Features

- A feature with an example (#6, #7):

  ```yaml
  key: value
  ## not a heading
  ```

  And more text about it (#8)
* A bullet with another marker (#9)

## Maintenance

1. A numbered item (#10)
"""


def _messages(markdown: str) -> list[tuple[int, str]]:
    """Return the line and the start of the message of each finding.

    Args:
        markdown: Curated release notes.

    Returns:
        Line and first three words of the message of each finding.
    """
    return [
        (finding.line, " ".join(finding.message.split()[:3]))
        for finding in release_notes.check(markdown)
    ]


@pytest.mark.parametrize(
    "markdown",
    [
        CURATED,
        # The intro alone, and sections with closing hashes
        "A fix release.\n",
        "Intro.\n\n## Fixes ##\n\n- Fix (#1)\n",
        # Code blocks in the intro, headings in code blocks
        "Intro.\n\n```text\n## Unknown\n```\n\n## Fixes\n\n- Fix (#1)\n",
        # Fences close only with the same character, at least as long, and
        # nothing else on the line
        "Intro.\n\n## Fixes\n\n- Fix (#1):\n\n  ````md\n  ```\n  ## No\n  ```\n"
        "  ````\n\n  More (#2)\n",
        "Intro.\n\n## Fixes\n\n- Fix (#1):\n\n  ```\n  ~~~\n  ``` x\n  ```\n\n"
        "  More (#2)\n",
        # HTML comments, and a byte order mark
        "<!-- Notes of 0.3.0 -->\nIntro.\n\n## Fixes\n\n<!-- comment -->\n- Fix (#1)\n",
        "\ufeffIntro.\n\n## Fixes\n\n- Fix (#1)\n",
        "Intro.\n\n## Fixes\n\n- Fix (#1)\n    <!-- c -->\n- Fix (#2)\n<!-- c -->\n",
        "Intro.\n\n## Fixes\n\n- Fix (#1)\n\n<!-- c -->\n\n- Fix (#2)\n",
        # Code blocks may show the generated parts
        "Intro.\n\n```md\n**Full Changelog**: https://x/compare/a...b\n```\n",
        # Numbers wrapped over lines
        "Intro.\n\n## Fixes\n\n- Fix (#1,\n  #2; #3,\n  #4)\n",
        # Hashes that are no headings
        "Intro.\n\n## Fixes\n\n- Fix of\n#12 (#13)\n",
    ],
)
def test_check_valid(markdown: str) -> None:
    """Notes in the agreed format have no findings."""
    assert release_notes.check(markdown) == []


@pytest.mark.parametrize(
    ("markdown", "messages"),
    [
        # No intro
        ("", [(1, "No intro paragraph")]),
        ("<!-- comment -->\n", [(1, "No intro paragraph")]),
        # Lists and code blocks are no intro paragraph
        ("- Item\n\n## Fixes\n\n- Fix (#1)\n", [(3, "No intro paragraph")]),
        ("```\ncode\n```\n\n## Fixes\n\n- Fix (#1)\n", [(5, "No intro paragraph")]),
        (
            "<!-- a --> Intro <!-- b -->\n\n## Fixes\n\n- Fix (#1)\n",
            [],
        ),
        (
            "<!-- comment -->\n## Fixes\n\n- Fix (#1)\n",
            [(2, "No intro paragraph")],
        ),
        ("\ufeff## Fixes\n\n- Fix (#1)\n", [(1, "No intro paragraph")]),
        ("\n\n", [(2, "No intro paragraph")]),
        (
            "## Fixes\n\n- Fix (#1)\n",
            [(1, "No intro paragraph")],
        ),
        # Other headings
        (
            "# TRS-Filer 0.3.0\n\nIntro.\n",
            [(1, "Heading of level"), (1, "No intro paragraph")],
        ),
        (
            "Intro.\n\n## Fixes\n\n### API\n\n- Fix (#1)\n",
            [(3, "Empty section"), (5, "Heading of level")],
        ),
        (
            "Intro.\n\n## New features\n\n- Feature (#1)\n",
            [(3, "Unknown section 'New")],
        ),
        (
            "Intro.\n\n#\n",
            [(3, "Heading of level")],
        ),
        # Setext headings and thematic breaks
        ("Intro\n===\n", [(2, "Setext heading or")]),
        ("Intro.\n\n## Fixes\n\n- Fix (#1)\n\n---\n", [(7, "Setext heading or")]),
        ("Intro.\n\n***\n", [(3, "Setext heading or")]),
        # Order, duplicates and empty sections
        (
            "Intro.\n\n## Fixes\n\n- Fix (#1)\n\n## Features\n\n- Feature (#2)\n",
            [(7, "Section 'Features' after")],
        ),
        (
            "Intro.\n\n## Fixes\n\n- Fix (#1)\n\n## Fixes\n\n- Fix (#2)\n",
            [(7, "Section 'Fixes' after")],
        ),
        (
            "Intro.\n\n## Fixes\n\n## Maintenance\n\n- Chore (#1)\n",
            [(3, "Empty section")],
        ),
        ("Intro.\n\n## Fixes\n", [(3, "Empty section")]),
        # Parts that the release workflow adds
        (
            "Intro.\n\n## Commits\n\n* fix by @a in https://x/pull/1\n",
            [(3, "Section 'Commits': the")],
        ),
        (
            "Intro.\n\n**Full Changelog**: https://x/compare/a...b\n",
            [(3, "'**Full Changelog**' line:")],
        ),
        # Sections hold bullets only
        (
            "Intro.\n\n## Fixes\n\n- Fix (#1)\n\nA paragraph.\n",
            [(7, "Sections hold bullets")],
        ),
        (
            "Intro.\n\n## Fixes\n\nA paragraph.\n\n- Fix (#1)\n",
            [(5, "Sections hold bullets")],
        ),
        (
            "Intro.\n\n## Fixes\n\n```\ncode\n```\n\n- Fix (#1)\n",
            [(5, "Sections hold bullets")],
        ),
        # Bullets end with their issue and pull request numbers
        (
            "Intro.\n\n## Fixes\n\n- Fix\n- Fix (#1).\n- Fix (#1) more\n"
            "- Fix (1, 2)\n- Fix (#a)\n- Fix #1\n",
            [
                (5, "Bullet doesn't end"),
                (6, "Bullet doesn't end"),
                (7, "Bullet doesn't end"),
                (8, "Bullet doesn't end"),
                (9, "Bullet doesn't end"),
                (10, "Bullet doesn't end"),
            ],
        ),
        (
            "Intro.\n\n## Fixes\n\n- Fix (#1):\n\n  More text.\n",
            [(7, "Bullet doesn't end")],
        ),
        # Unclosed code blocks
        (
            "Intro.\n\n## Fixes\n\n- Fix (#1)\n\n  ```\n  code\n",
            [(8, "Bullet doesn't end"), (8, "Unclosed fenced code")],
        ),
    ],
)
def test_check_invalid(markdown: str, messages: list[tuple[int, str]]) -> None:
    """Notes that differ from the agreed format have findings."""
    assert _messages(markdown) == messages


@pytest.mark.parametrize("notes", sorted((ROOT / "docs/releases").glob("*.md")))
def test_curated_notes(notes: Path) -> None:
    """The curated notes in the repository are in the agreed format."""
    assert release_notes.check(notes.read_text(encoding="utf-8")) == []


def test_main_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`check` passes for notes in the agreed format."""
    notes = tmp_path / "0.3.0.md"
    notes.write_text(CURATED, encoding="utf-8")
    assert release_notes.main(["check", str(notes)]) == 0
    assert capsys.readouterr() == ("", "")


def test_main_check_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`check` prints findings as error annotations."""
    notes = tmp_path / "0.3.0.md"
    notes.write_text("Intro.\n\n## Fixes\n", encoding="utf-8")
    assert release_notes.main(["check", str(notes)]) == 1
    assert capsys.readouterr() == ("", f"::error file={notes},line=3::Empty section\n")


def test_main_unreadable(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Files that can't be read fail with an error annotation."""
    notes = tmp_path / "0.3.0.md"
    assert release_notes.main(["check", str(notes)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("::error::Can't read the notes: ")


def test_script(tmp_path: Path) -> None:
    """The script runs as the release workflow calls it."""
    notes = tmp_path / "0.3.0.md"
    notes.write_text(CURATED, encoding="utf-8")
    result = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [sys.executable, "-I", str(SCRIPT), "check", str(notes)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize(
    "link",
    [
        "https://trs-filer.readthedocs.io/en/latest/upgrading/",
        "https://trs-filer.readthedocs.io/en/stable/",
        "https://github.com/elixir-cloud-aai/trs-filer/blob/dev/README.md",
        "https://github.com/elixir-cloud-aai/trs-filer/tree/main/docs",
        "https://github.com/elixir-cloud-aai/trs-filer/releases/latest",
        "https://raw.githubusercontent.com/elixir-cloud-aai/trs-filer/dev/x",
    ],
)
def test_check_moving_links(link: str) -> None:
    """Links to versions that move are rejected, also in sections."""
    markdown = f"Intro, [docs]({link}).\n\n## Fixes\n\n- Fix, see <{link}> (#1)\n"
    assert _messages(markdown) == [(1, "Link to a"), (5, "Link to a")]


@pytest.mark.parametrize(
    "link",
    [
        "https://trs-filer.readthedocs.io/en/v0.3.0/upgrading/",
        "https://github.com/elixir-cloud-aai/trs-filer/blob/v0.3.0/README.md",
        "https://github.com/elixir-cloud-aai/trs-filer/tree/dev-notes/docs",
        "https://example.org/en/latest/",
    ],
)
def test_check_versioned_links(link: str) -> None:
    """Links to a release, and other sites' links, are accepted."""
    assert release_notes.check(f"Intro, [docs]({link}).\n") == []


@pytest.mark.parametrize(
    ("markdown", "line"),
    [
        # Inline links and images, also with angle brackets or a title
        ("Intro, [Upgrading](../upgrading.md#from-100rc1).\n", 1),
        ("Intro, [Upgrading](upgrading.md).\n", 1),
        ("Intro, [docs](./index.md 'Docs').\n", 1),
        ("Intro, [docs](/docs/index.md).\n", 1),
        ("Intro, [docs](//example.org/docs/).\n", 1),
        ("Intro, [docs](<../upgrading.md>).\n", 1),
        ("Intro, ![logo](images/logo.png).\n", 1),
        ("Intro, [nothing]().\n", 1),
        # Targets on the line after the text
        ("Intro, [Upgrading](\n  ../upgrading.md).\n", 2),
        # In sections, and with link text over lines
        ("Intro.\n\n## Fixes\n\n- Fix, see [the\n  docs](../x.md) (#1)\n", 6),
        # Reference definitions
        ("Intro, [Upgrading][up].\n\n[up]: ../upgrading.md\n", 3),
        ("Intro, [Upgrading][up].\n\n   [up]:  <upgrading.md> 'Up'\n", 3),
        ("Intro, [Upgrading][up].\n\n[up]:\n  ../upgrading.md\n", 4),
        ("Intro.\n\n> [Upgrading][up].\n>\n> [up]: ../upgrading.md\n", 5),
        ("Intro.\n\n> [Upgrading][up].\n>\n>  [up]: ../upgrading.md\n", 5),
        ("Intro.\n\n> [Upgrading][up].\n>\n> [up]:\n> ../upgrading.md\n", 6),
        ("Intro.\n\n> See [Upgrading](\n> ../upgrading.md).\n", 4),
        # Reference definitions in list items and other containers, also
        # nested and indented
        ("Intro, [a][a].\n\n- [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n* [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n+ [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n1. [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n12) [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n- item\n\n  [a]: ../x.md\n", 5),
        ("Intro, [a][a].\n\n- item\n\n      [a]: ../x.md\n", 5),
        ("Intro, [a][a].\n\n> - [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n- > 1. [a]: ../x.md\n", 3),
        ("Intro, [a][a].\n\n- [a]:\n  ../x.md\n", 4),
        # Lines of paragraphs that look like definitions count too
        ("Intro text that ends\n[Upgrading]: a section name.\n", 2),
        # HTML
        ('Intro, <a href="../upgrading.md">Upgrading</a>.\n', 1),
        ("Intro, <img src='logo.png' alt='logo'>.\n", 1),
        ("Intro, <a HREF=upgrading.md>Upgrading</a>.\n", 1),
        ('Intro, <a href=\n"../x.md">x</a>.\n', 2),
        ('Intro, <img src=""> logo.\n', 1),
        ('Intro, <svg><use xlink:href="docs/x.svg"/></svg>.\n', 1),
        ('Intro, <a/href="docs/x.md">x</a>.\n', 1),
        (
            '<picture><source srcset="logo-dark.png 1x, https://x.org/l.png 2x">'
            '<img src="https://x.org/l.png"></picture> Intro.\n',
            1,
        ),
        # Each attribute and each URL of a srcset on its own, also after a
        # quoted `>`
        ('<img src="https://x.org/a.png" srcset="b.png"> Intro.\n', 1),
        ('<img srcset="https://x.org/a.png 1x, b.png 2x"> Intro.\n', 1),
        ('Intro, <a title="a > b" href="../x.md">x</a>.\n', 1),
        # Escaped brackets in reference labels
        ("Intro, [a][foo\\]].\n\n[foo\\]]: ../guide.md\n", 3),
        # Destinations end at ASCII whitespace only, and other spaces are
        # part of them
        ("Intro, [x](\u00a0../x.md).\n", 1),
        ("Intro, [x](\u00a0https://example.org/).\n", 1),
        # Also in code, as the notes are published as written
        ("Intro.\n\n```md\n[Upgrading](upgrading.md)\n```\n", 4),
        # At the very start of the notes, as the shared check rejects it too
        ("src=y.png\n", 1),
    ],
)
def test_check_relative_links(markdown: str, line: int) -> None:
    """Relative links are rejected: they don't work in the release body."""
    assert [
        (finding.line, finding.message.endswith(release_notes.RELATIVE_LINK))
        for finding in release_notes.check(markdown)
    ] == [(line, True)]


@pytest.mark.parametrize(
    "markdown",
    [
        "Intro, [docs](https://trs-filer.readthedocs.io/en/v1.0.0/).\n",
        "Intro, [docs](HTTPS://example.org/) and [mail](mailto:a@example.org).\n",
        "Intro, [docs](<https://example.org/a b>).\n",
        "Intro, <https://example.org/>.\n",
        "Intro, [docs][d].\n\n[d]: https://example.org/\n",
        "Intro, [d]: not a definition, and [b] (c).\n",
        'Intro, <a href="https://example.org/">docs</a>.\n',
        # Targets on the next line of block quotes
        "> [!IMPORTANT]\n> See [the docs](\n> https://example.org/x).\n",
        "Intro, [a][a].\n\n> [a]:\n> https://example.org/x\n",
    ],
)
def test_check_absolute_links(markdown: str) -> None:
    """Links with a scheme are accepted."""
    assert release_notes.check(markdown) == []


@pytest.mark.parametrize(
    ("markdown", "line"),
    [
        # Links within the page
        ("Intro, [below](#fixes).\n", 1),
        ("Intro, [below][b].\n\n[b]: #fixes\n", 3),
        ('Intro, <a href="#fixes">below</a>.\n', 1),
        # No links, but the action's pattern matches
        ("Intro, with a footnote[^1].\n\n[^1]: The footnote.\n", 3),
        ('<img data-src="logo.png" src="https://example.org/logo.png"> Intro.\n', 1),
        ("Intro, <https://example.org/search?src=mail>.\n", 1),
        ("Intro, set `src = config`.\n", 1),
    ],
)
def test_check_shared_action(markdown: str, line: int) -> None:
    """What the shared action takes for relative links is rejected, once.

    The release workflow runs the action's check only once the tag, which
    can't be moved, is pushed, so this check must not be laxer.
    """
    assert [
        (finding.line, finding.message.startswith("Relative link"))
        for finding in release_notes.check(markdown)
    ] == [(line, True)]


def test_check_relative_and_moving_links() -> None:
    """Relative links and links to versions that move are both reported."""
    markdown = (
        "Intro.\n\n## Fixes\n\n- Fix, see [docs](../x.md) (#1)\n"
        "- Fix, see <https://trs-filer.readthedocs.io/en/latest/> (#2)\n"
    )
    assert _messages(markdown) == [(5, "Relative link ('../x.md'):"), (6, "Link to a")]


@pytest.mark.parametrize(
    ("markdown", "target"),
    [
        ("Intro, [Upgrading](../upgrading.md#x).\n", "../upgrading.md#x"),
        ("Intro, [x](\u00a0../x.md).\n", "\u00a0../x.md"),
        ('Intro, <img srcset=" a.png 1x, https://x.org/b.png 2x">.\n', "a.png"),
        ('Intro, <a href=" ../x.md ">x</a>.\n', "../x.md"),
    ],
)
def test_check_relative_link_message(markdown: str, target: str) -> None:
    """The finding names the link target."""
    assert [finding.message for finding in release_notes.check(markdown)] == [
        f"Relative link ('{target}'): {release_notes.RELATIVE_LINK}"
    ]


def test_moving_links_as_chart_readme() -> None:
    """The links to versions that move are those of `chart_readme.py`."""
    spec = importlib.util.spec_from_file_location(
        "chart_readme", ROOT / "scripts/chart_readme.py"
    )
    assert spec and spec.loader
    chart_readme = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chart_readme)
    assert release_notes.UNVERSIONED.pattern == chart_readme.UNVERSIONED.pattern
    assert release_notes.UNVERSIONED.flags == chart_readme.UNVERSIONED.flags
