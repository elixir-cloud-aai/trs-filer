"""Check curated release notes.

Release notes follow the format agreed for all repositories of the
organization (see "Versioning and releases" in `docs/development.md`):

1. An intro paragraph saying what the release brings, with a link to the
   upgrade or migration guide if there is one.
2. Grouped sections, in the order of `SECTIONS`, with empty ones left out;
   each bullet ends with its issue and pull request numbers, e.g.,
   `(#12, #34)`.
3. `## Commits`: GitHub's generated notes, verbatim (including "New
   Contributors"), without their `## What's Changed` header.
4. Last, GitHub's generated `**Full Changelog**: ...` line.

The release body never changes, so curated notes must not link to versions
that move (`UNVERSIONED`, e.g., the latest docs or branch `dev`), but to the
release's (e.g., `/en/vX.Y.Z/`, `blob/vX.Y.Z/`). Relative links (e.g.,
`../upgrading.md`), which work in the docs built from `docs/releases/`, don't
work in the release body, so curated notes link with full URLs. Links within
the page (`#...`) are rejected too, as the shared action (below) rejects them.

The curated notes (`docs/releases/<version>.md`) hold parts 1 and 2; the
release workflow (`.github/workflows/release.yml`) creates the release with
the shared action `elixir-cloud-aai/.github/actions/publish-release`, which
checks the format too and adds parts 3 and 4 from GitHub's `generate-notes`
API. That check runs only once the tag is pushed, so this one, which CI and
maintainers run before, must reject all that it rejects (`SHARED_RELATIVE`).
It also rejects links to versions that move, relative URLs of `srcset`, and
relative targets on the line after the link's text.

Commands:
    `check <notes>`: check the structure of curated notes.

Errors are printed as GitHub annotations to standard error. Only the stdlib
is used, so the workflow runs it without installing the app.
"""

import argparse
import bisect
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys

# Headings of the curated notes, in their order; all are optional
SECTIONS = (
    "Breaking changes",
    "Features",
    "Security",
    "Fixes",
    "Documentation",
    "Maintenance",
)
# Added by the release workflow (the shared action), after the curated sections
COMMITS = "Commits"
# Start of the last line of GitHub's generated notes, which the curated notes
# must not have
FULL_CHANGELOG = "**Full Changelog**"

# ATX headings (`## Title`)
HEADING = re.compile(
    r" {0,3}(?P<level>#{1,6})(?:[ \t]+(?P<title>.*?))??(?:[ \t]+#*)?[ \t]*"
)
# Setext heading underlines (`---`, `===`) and thematic breaks (also `***`,
# `___`), which are rejected: a line of `-` or `=` under a paragraph makes it
# a heading
UNDERLINE = re.compile(r" {0,3}(?:(?:-[ \t]*)+|=+[ \t]*|(?:[*_][ \t]*){3,})")
# Opening and closing lines of fenced code blocks: a block closes with a line
# of the same character, at least as long as the opening one, and nothing else
FENCE = re.compile(r"[ \t]*(?P<marker>`{3,}|~{3,})(?P<rest>.*)")
# Top-level list items (bullets or numbered)
ITEM = re.compile(r"(?:[-*+]|[0-9]+[.)])(?:[ \t]|$)")
# The end of a bullet: its issue and pull request numbers, e.g., `(#12, #34)`
# (only the pull request's if it closes no issue)
REFERENCES = re.compile(r".*\(#[0-9]+(?:[,;][ \t]*#[0-9]+)*\)", re.ASCII)

BULLETS_ONLY = "Sections hold bullets only, e.g., - <change> (#12, #34)"

# Docs on Read the Docs and repository on GitHub, and links to versions of
# them that move, as in `scripts/chart_readme.py` (copied, so that each
# script runs on its own; the tests check that they match)
DOCS_HOST = "trs-filer.readthedocs.io"
REPOSITORY = "elixir-cloud-aai/trs-filer"
_MOVING = r"(?![\w.-])"
UNVERSIONED = re.compile(
    rf"{re.escape(DOCS_HOST)}/(?:en/)?(?:latest|stable){_MOVING}"
    rf"|github\.com/{re.escape(REPOSITORY)}/"
    rf"(?:blob|tree|raw|edit|blame|commits)/(?:refs/heads/)?(?:dev|main|HEAD)"
    rf"{_MOVING}"
    rf"|github\.com/{re.escape(REPOSITORY)}/releases/latest{_MOVING}"
    rf"|raw\.githubusercontent\.com/{re.escape(REPOSITORY)}/"
    rf"(?:refs/heads/)?(?:dev|main|HEAD){_MOVING}",
    re.ASCII | re.IGNORECASE,
)
MOVING_LINK = (
    "Link to a version that moves (e.g., latest docs, branch dev): the release"
    " body never changes, so link the release's (/en/vX.Y.Z/, blob/vX.Y.Z/)"
)
# Whitespace before a link target, also a line break (in block quotes, with
# the quote markers of the next line)
_NEXT_LINE = r"[ \t]*(?:\n[ \t]*(?:>[ \t]*)*)?"
# Start of a line in containers: indentation, and markers of block quotes and
# list items (`>`, `-`, `*`, `+`, `1.`, `1)`), also nested, in any order
_CONTAINERS = r"(?:[ \t]*(?:>|(?:[-*+]|[0-9]{1,9}[.)])[ \t]))*[ \t]*"
# Link targets of inline links and images (`[text](target)`) and of reference
# definitions (`[label]: target`, also in block quotes and list items, at any
# indentation, not footnotes), both also on the next line or in angle
# brackets. Matches outside links (e.g., in code, or lines of paragraphs that
# look like definitions) count too, like `UNVERSIONED`
LINK_TARGET = re.compile(
    rf"\]\({_NEXT_LINE}(?:<([^<>\n]*)>|([^\s)]*))"
    rf"|^{_CONTAINERS}\[(?!\^)(?:\\.|[^\\\]\n])+\]:{_NEXT_LINE}"
    r"(?:<([^<>\n]*)>|(\S+))",
    re.ASCII | re.MULTILINE,
)
# Links of HTML: the attributes `href`, `src` and `srcset` (name, then the
# value, quoted or not), also namespaced (e.g., `xlink:href`), each on its
# own, wherever they are (also outside tags, in code), but not as parts of
# other names (`data-src`) or of URLs (`?src=`)
HTML_LINK = re.compile(
    r"(?:^|(?<=[\s/:\"']))(href|src|srcset)\s*=\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+))",
    re.ASCII | re.IGNORECASE,
)
# URLs of a `srcset`: the first word of each candidate, separated by commas
SRCSET_URL = re.compile(r"(?:^|,)\s*([^\s,]+)", re.ASCII)
# Whitespace around link targets (ASCII only: GitHub keeps other spaces, e.g.,
# no-break spaces, in the target)
_SPACE = " \t\n\r\f"
# Targets that aren't relative: with a scheme (e.g., `https:`, `mailto:`)
ABSOLUTE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:", re.ASCII)
RELATIVE_LINK = (
    "relative links work in the docs, but not in the release body; link the"
    " release's docs with their URL (https://.../en/vX.Y.Z/...)"
)
# What the shared action `publish-release` takes for relative links, line by
# line: its pattern `RELATIVE` (v1.3.0, `publish.py`; copied, keep it the same
# when the pin of the action moves). It also matches text that is no link,
# e.g., footnotes (`[^1]: ...`), `src=` in URLs or code, and `data-src`
_NO_SCHEME = r"(?:<|(?!<))(?![a-z][a-z0-9+.-]*:)"
SHARED_RELATIVE = re.compile(
    rf"\]\([ \t]*{_NO_SCHEME}[^)\s<>]"
    rf"|^ {{0,3}}\[[^\]]+\]:[ \t]*{_NO_SCHEME}[^\s<>]"
    r"|\b(?:href|src)[ \t]*=[ \t]*[\"']?(?![a-z][a-z0-9+.-]*:)[^\s\"'>]",
    re.ASCII | re.IGNORECASE,
)


@dataclass(frozen=True)
class Finding:
    """A problem in the structure of curated release notes.

    Attributes:
        line: Number of the line (from 1).
        message: What is wrong.
    """

    line: int
    message: str


def _is_comment(line: str) -> bool:
    """Return whether a line is a single HTML comment, which counts as blank.

    Comments over several lines are not supported. Lines are checked one by
    one, so this is no HTML filter (the notes are published as written).

    Args:
        line: Line of the notes.

    Returns:
        Whether the line, without surrounding whitespace, is one comment.
    """
    text = line.strip()
    return (
        len(text) >= len("<!---->")
        and text.startswith("<!--")
        and text.endswith("-->")
        and "-->" not in text[len("<!--") : -len("-->")]
    )


def _heading_finding(
    number: int, level: int, title: str, last: int | None
) -> Finding | None:
    """Return the problem of a heading of curated notes, if any.

    Args:
        number: Number of the heading's line.
        level: Level of the heading (number of `#`).
        title: Title of the heading.
        last: Index in `SECTIONS` of the last valid section before, if any.

    Returns:
        A finding unless the heading is a section of `SECTIONS` after `last`.
    """
    allowed = ", ".join(SECTIONS)
    if level != 2:
        return Finding(
            number,
            f"Heading of level {level} ('{title}'): only sections"
            f" ('## <title>') are allowed: {allowed}",
        )
    if title == COMMITS:
        return Finding(
            number,
            f"Section '{COMMITS}': the release workflow adds it from GitHub's"
            " generated notes",
        )
    if title not in SECTIONS:
        return Finding(
            number, f"Unknown section '{title}': allowed are, in this order: {allowed}"
        )
    if last is not None and SECTIONS.index(title) <= last:
        return Finding(
            number,
            f"Section '{title}' after '{SECTIONS[last]}': sections are in this"
            f" order, each once: {allowed}",
        )
    return None


@dataclass
class _Checker:
    """State of the check of curated release notes, line by line.

    Attributes:
        findings: Findings so far.
        intro: Whether the intro has a paragraph (not only lists or code).
        heading_line: Line of the current heading (0 in the intro).
        valid: Whether the current heading is a valid section.
        bullets: Number of bullets in the current section.
        last: Index in `SECTIONS` of the last valid section, if any.
        item: Lines of the current bullet (number, text).
        fence: Marker of the open fenced code block (e.g., ```` ``` ````), if
            any.
        previous_blank: Whether the previous line is blank.
    """

    findings: list[Finding] = field(default_factory=list)
    intro: bool = False
    heading_line: int = 0
    valid: bool = False
    bullets: int = 0
    last: int | None = None
    item: list[tuple[int, str]] = field(default_factory=list)
    fence: str | None = None
    previous_blank: bool = True

    def run(self, lines: list[str]) -> list[Finding]:
        """Check the lines of curated notes.

        Args:
            lines: Lines of the notes.

        Returns:
            The findings, in the order of their lines.
        """
        for number, line in enumerate(lines, start=1):
            self._line(number, line)
        self._close_section()
        if self.fence:
            self.findings.append(Finding(len(lines), "Unclosed fenced code block"))
        if not self.intro:
            self.findings.append(Finding(max(len(lines), 1), "No intro paragraph"))
        return sorted(self.findings, key=lambda finding: finding.line)

    def _line(self, number: int, line: str) -> None:
        """Check a line.

        Args:
            number: Number of the line.
            line: Text of the line.
        """
        fence = FENCE.fullmatch(line)
        if self.fence or fence:
            self._code(number, line, fence)
            return
        if line.lstrip().startswith(FULL_CHANGELOG):
            self.findings.append(
                Finding(
                    number,
                    f"'{FULL_CHANGELOG}' line: the release workflow adds GitHub's",
                )
            )
        heading = HEADING.fullmatch(line)
        if heading:
            self._heading(number, len(heading["level"]), heading["title"] or "")
            return
        blank = not line.strip() or _is_comment(line)
        if not blank and UNDERLINE.fullmatch(line):
            self.findings.append(
                Finding(
                    number,
                    "Setext heading or thematic break: use no headings but the"
                    " sections, and no rules",
                )
            )
        elif self.heading_line == 0:
            # A paragraph, not a list
            self.intro = self.intro or not (blank or ITEM.match(line))
        elif blank:
            if self.item:
                # As a blank line (also comments)
                self.item.append((number, ""))
        elif ITEM.match(line):
            self._close_item()
            self.item = [(number, line)]
            self.bullets += 1
        elif self.item and (line[0] in " \t" or not self.previous_blank):
            # Indented content of the bullet, or a lazy continuation line of
            # its paragraph
            self.item.append((number, line))
        elif self.valid:
            self.findings.append(Finding(number, BULLETS_ONLY))
        self.previous_blank = blank

    def _code(self, number: int, line: str, fence: re.Match[str] | None) -> None:
        """Check a line of a fenced code block, or a fence.

        Code blocks belong to the intro or to a bullet.

        Args:
            number: Number of the line.
            line: Text of the line.
            fence: Match of `FENCE` on the line, if any.
        """
        if self.fence is None and fence:
            self.fence = fence["marker"]
            # Code blocks in the intro don't make it one
            if self.heading_line and not self.item and self.valid:
                self.findings.append(Finding(number, BULLETS_ONLY))
        elif (
            self.fence
            and fence
            and fence["marker"][0] == self.fence[0]
            and len(fence["marker"]) >= len(self.fence)
            and not fence["rest"].strip()
        ):
            self.fence = None
        if self.heading_line and self.item:
            self.item.append((number, line))
        self.previous_blank = False

    def _heading(self, number: int, level: int, title: str) -> None:
        """Check a heading, which starts a section.

        Args:
            number: Number of the heading's line.
            level: Level of the heading (number of `#`).
            title: Title of the heading.
        """
        self._close_section()
        title = title.strip()
        finding = _heading_finding(number, level, title, self.last)
        if finding:
            self.findings.append(finding)
        else:
            self.last = SECTIONS.index(title)
        self.heading_line, self.valid, self.bullets = number, finding is None, 0
        if not self.intro:
            self.findings.append(
                Finding(number, "No intro paragraph before the first section")
            )
            self.intro = True
        self.previous_blank = False

    def _close_item(self) -> None:
        """Check that the current bullet ends with its numbers, and end it."""
        content = [(number, line) for number, line in self.item if line.strip()]
        # The numbers may be wrapped over lines
        text = " ".join(line.strip() for _, line in content)
        # Only in valid sections, as invalid headings have findings already
        if self.valid and content and not REFERENCES.fullmatch(text):
            self.findings.append(
                Finding(
                    content[-1][0],
                    "Bullet doesn't end with its issue and pull request"
                    " numbers, e.g., (#12, #34)",
                )
            )
        self.item = []

    def _close_section(self) -> None:
        """End the current bullet and section; valid ones must have bullets."""
        self._close_item()
        if self.valid and self.bullets == 0:
            self.findings.append(Finding(self.heading_line, "Empty section"))


def _link_targets(text: str) -> Iterator[tuple[int, str]]:
    """Yield the link targets of curated notes (`LINK_TARGET`, `HTML_LINK`).

    Args:
        text: Curated release notes, lines joined with line feeds.

    Yields:
        The position of each link target in the text, and the target.
    """
    for match in LINK_TARGET.finditer(text):
        # The only group that matched: each alternative has one, and none
        # is nested (never 0, the whole match)
        group = match.lastindex or 0
        yield match.start(group), match[group]
    for match in HTML_LINK.finditer(text):
        # The value, which closes after the name (group 1)
        group = match.lastindex or 0
        if match[1].lower() != "srcset":
            yield match.start(group), match[group]
            continue
        for url in SRCSET_URL.finditer(match[group]):
            yield match.start(group) + url.start(1), url[1]


def _relative_links(text: str) -> list[Finding]:
    """Return the relative links of curated notes (see `_link_targets`).

    Args:
        text: Curated release notes, lines joined with line feeds.

    Returns:
        A finding for each link target without a scheme (`ABSOLUTE`), also
        an empty one, on its line, and one for each other line that the
        shared action rejects (`SHARED_RELATIVE`).
    """
    # Positions of the line feeds, to find the line of each target
    breaks = [index for index, character in enumerate(text) if character == "\n"]
    findings = []
    for position, target in _link_targets(text):
        stripped = target.lstrip(_SPACE)
        if not ABSOLUTE.match(stripped):
            start = position + len(target) - len(stripped)
            findings.append(
                Finding(
                    bisect.bisect_right(breaks, start) + 1,
                    f"Relative link ('{stripped.rstrip(_SPACE)}'): {RELATIVE_LINK}",
                )
            )
    found = {finding.line for finding in findings}
    findings += [
        Finding(
            number,
            "Relative link, or text that the shared action publish-release"
            " takes for one (e.g., a footnote or 'src='): use full URLs, and"
            " reword the rest",
        )
        for number, line in enumerate(text.split("\n"), start=1)
        if number not in found and SHARED_RELATIVE.search(line)
    ]
    return findings


def check(markdown: str) -> list[Finding]:
    """Return the problems in the structure of curated release notes.

    Args:
        markdown: Curated release notes (parts 1 and 2 of the format).

    Returns:
        The findings, in the order of their lines; none if the notes have an
        intro paragraph (lists and code blocks alone don't count), then only
        headings of `SECTIONS` (level 2, each once, in their order, none
        empty), holding bullets only, each ending with its issue and pull
        request numbers, and none of the parts that the release workflow adds
        (`## Commits`, the `**Full Changelog**` line), no links to versions
        that move (`UNVERSIONED`) and no relative links (`_link_targets`). An
        HTML comment on a line of its own counts as a blank line.
    """
    lines = markdown.removeprefix("\ufeff").splitlines()
    findings = _Checker().run(lines)
    findings += [
        Finding(number, MOVING_LINK)
        for number, line in enumerate(lines, start=1)
        if UNVERSIONED.search(line)
    ]
    # Joined with line feeds, so that line numbers match those of `lines`
    findings += _relative_links("\n".join(lines))
    return sorted(findings, key=lambda finding: finding.line)


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command (see the module's docstring).

    Args:
        argv: Command-line arguments, without the program name; those of the
            process if `None`.

    Returns:
        The exit status: 0 on success, 1 if the curated notes have findings or
        can't be read.
    """
    parser = argparse.ArgumentParser(description="Check curated release notes.")
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="check curated notes")
    check_parser.add_argument("notes", type=Path, help="curated notes")
    args = parser.parse_args(argv)
    notes: Path = args.notes
    try:
        curated = notes.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"::error::Can't read the notes: {error}", file=sys.stderr)
        return 1
    findings = check(curated)
    for finding in findings:
        print(
            f"::error file={notes},line={finding.line}::{finding.message}",
            file=sys.stderr,
        )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
