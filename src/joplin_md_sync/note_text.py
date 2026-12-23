"""Headings, sections, snippets, and partial edits of Markdown note bodies."""

from __future__ import annotations

import re
from dataclasses import dataclass

_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?")
_SETEXT = re.compile(r" {0,3}(=+|-+)[ \t]*")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
# Quotes, list items, and tables end a paragraph, so no underlined (setext)
# heading can include them.
_BLOCK_START = re.compile(r" {0,3}(?:>|[-+*][ \t]|\d{1,9}[.)][ \t]|\|)")
_SECTION_PATH = re.compile(r"\d+(?:\.\d+)*")
_SEARCH_TERM = re.compile(r'(-?)(?:(\w+):)?(?:"([^"]*)"|(\S+))')

SNIPPET_CHARS = 240


class NoteTextError(ValueError):
    """A section or partial edit cannot be resolved in the note body."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Section:
    """One heading with its subsections, as character offsets into the body."""

    path: str
    heading: str
    level: int
    start: int
    end: int


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _headings(body: str) -> list[tuple[int, str, int]]:
    headings: list[tuple[int, str, int]] = []
    fence = ""
    paragraph: tuple[str, int] | None = None
    offset = 0
    for raw in body.splitlines(keepends=True):
        start, offset = offset, offset + len(raw)
        line = raw.rstrip("\r\n")
        fence_match = _FENCE.fullmatch(line)
        if fence:
            if (
                fence_match
                and fence_match[1][0] == fence[0]
                and len(fence_match[1]) >= len(fence)
                and not fence_match[2].strip()
            ):
                fence = ""
            continue
        if fence_match and not (fence_match[1][0] == "`" and "`" in fence_match[2]):
            fence, paragraph = fence_match[1], None
            continue
        atx = _ATX.fullmatch(line)
        if atx:
            text = _normalized(atx[2] or "")
            unclosed = text.rstrip("#")
            if not unclosed or unclosed.endswith(" "):
                text = unclosed.rstrip()
            headings.append((len(atx[1]), text, start))
            paragraph = None
            continue
        setext = _SETEXT.fullmatch(line)
        if setext and paragraph:
            level = 1 if setext[1][0] == "=" else 2
            headings.append((level, _normalized(paragraph[0]), paragraph[1]))
            paragraph = None
            continue
        if not line.strip() or setext or _BLOCK_START.match(line):
            paragraph = None
        elif paragraph:
            paragraph = (f"{paragraph[0]} {line}", paragraph[1])
        elif not line.startswith(("    ", "\t")):
            paragraph = (line, start)
    return headings


def note_sections(body: str) -> list[Section]:
    """Return section "0" (text before any heading) and every heading section.

    Paths follow heading nesting ("1", "1.2"). A heading belongs to the closest
    preceding shallower heading, so skipped levels still give unique paths.
    """
    headings = _headings(body)
    sections = [Section("0", "", 0, 0, headings[0][2] if headings else len(body))]
    stack: list[tuple[int, str]] = []
    children: dict[str, int] = {}
    for index, (level, heading, start) in enumerate(headings):
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent = stack[-1][1] if stack else ""
        children[parent] = children.get(parent, 0) + 1
        path = f"{parent}.{children[parent]}" if parent else str(children[parent])
        stack.append((level, path))
        end = next((item[2] for item in headings[index + 1 :] if item[0] <= level), len(body))
        sections.append(Section(path, heading, level, start, end))
    return sections


def note_outline(body: str) -> list[dict[str, object]]:
    """List section paths, headings, and sizes without the text itself."""
    sections = note_sections(body)
    return [
        {"path": item.path, "heading": item.heading, "chars": item.end - item.start}
        for item in sections
        if item.path != "0" or item.end > item.start or len(sections) == 1
    ]


def resolve_section(body: str, address: str) -> Section:
    """Find one section by its outline path or its exact heading text."""
    sections = note_sections(body)
    wanted = _normalized(address)
    for section in sections:
        if section.path == wanted:
            return section
    matches = [
        item for item in sections[1:] if item.heading.casefold() == wanted.casefold() and wanted
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        paths = ", ".join(item.path for item in matches)
        raise NoteTextError(
            f"several headings match {wanted!r}; use one of these paths: {paths}",
            code="SECTION_AMBIGUOUS",
        )
    kind = "path" if _SECTION_PATH.fullmatch(wanted) else "heading"
    raise NoteTextError(
        f"no section has the {kind} {wanted!r}; request the outline to list sections",
        code="SECTION_NOT_FOUND",
    )


def _search_patterns(query: str) -> list[re.Pattern[str]]:
    patterns = []
    for negated, field, phrase, word in _SEARCH_TERM.findall(query):
        if negated or field.casefold() not in {"", "body"}:
            continue
        words = [part for part in (phrase or word).replace("*", " ").split() if part]
        if words:
            expression = r"\s+".join(re.escape(part) for part in words)
            # Scripts from Thai onwards, such as Chinese, do not separate words.
            boundary = r"(?<!\w)" if ord(words[0][0]) < 0x0E00 else ""
            patterns.append(re.compile(boundary + expression, re.IGNORECASE))
    return patterns


def search_excerpt(body: str, query: str) -> dict[str, str]:
    """Return a snippet at the first matching term and the section holding it.

    The section is omitted when no term is found in the body, for example when
    only the title matched or the query consists of filters.
    """
    match = next((found for item in _search_patterns(query) if (found := item.search(body))), None)
    anchor = match.start() if match else 0
    start = max(0, anchor - SNIPPET_CHARS // 3)
    window = " ".join(body[start : start + SNIPPET_CHARS * 3].split())
    text = window[:SNIPPET_CHARS].rstrip()
    truncated = len(window) > len(text) or start + SNIPPET_CHARS * 3 < len(body)
    result = {"snippet": f"{'…' if start and text else ''}{text}{'…' if truncated else ''}"}
    if match:
        section = [item for item in note_sections(body) if item.start <= anchor < item.end][-1]
        result["section"] = section.path
        result["section_heading"] = section.heading
    return result


def edit_body(
    body: str, *, prepend: str = "", append: str = "", find: str | None = None, replace: str = ""
) -> str:
    """Replace one exact match, then add text on its own lines at either end."""
    if find is not None:
        count = body.count(find)
        # str.count skips overlapping matches, which are just as ambiguous.
        if count == 1 and body.find(find, body.find(find) + 1) >= 0:
            count = 2
        if count != 1:
            raise NoteTextError(
                "replace_text.find is not in the note body"
                if not count
                else "replace_text.find matches more than once; include more surrounding text",
                code="TEXT_AMBIGUOUS" if count else "TEXT_NOT_FOUND",
            )
        body = body.replace(find, replace, 1)
    if prepend:
        body = f"{prepend}{_line_break(prepend, body)}{body}"
    if append:
        body = f"{body}{_line_break(body, append)}{append}"
    return body


def _line_break(before: str, after: str) -> str:
    return "\n" if before and after and not before.endswith("\n") else ""
