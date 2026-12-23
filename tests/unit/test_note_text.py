"""Section parsing, search excerpts, and partial edits of note bodies."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from joplin_md_sync.note_text import (
    SNIPPET_CHARS,
    NoteTextError,
    edit_body,
    note_outline,
    note_sections,
    resolve_section,
    search_excerpt,
)


def test_sections_ignore_code_and_nest_irregular_levels() -> None:
    body = (
        "intro\r\n### Deep first ###\r\n```sh\n# comment\n```\n"
        "Title\n=====\ntext\n\n---\n- item\n---\n#hashtag\n### C#\n## B\n"
    )
    sections = note_sections(body)
    assert [(item.path, item.heading) for item in sections] == [
        ("0", ""),
        ("1", "Deep first"),
        ("2", "Title"),
        ("2.1", "C#"),
        ("2.2", "B"),
    ]
    assert body[sections[0].start : sections[0].end] == "intro\r\n"
    assert body[sections[2].start :].startswith("Title\n=====")
    assert sections[2].end == len(body)


def test_underline_after_a_list_or_quote_is_not_a_heading() -> None:
    body = "text\n- item\n---\n> quote\n---\n    code\n---\n"
    assert [item.path for item in note_sections(body)] == ["0"]


def test_note_without_headings_is_one_section() -> None:
    assert note_outline("plain") == [{"path": "0", "heading": "", "chars": 5}]
    assert note_outline("") == [{"path": "0", "heading": "", "chars": 0}]


def test_section_lookup_by_path_or_unique_heading() -> None:
    body = "# A\n## Same\n# B\n## Same\n## Only  One\n"
    assert resolve_section(body, "2.1").start == body.rindex("## Same")
    assert resolve_section(body, "only one").path == "2.2"
    with pytest.raises(NoteTextError, match=r"1\.1, 2\.1") as ambiguous:
        resolve_section(body, "Same")
    assert ambiguous.value.code == "SECTION_AMBIGUOUS"
    for address in ("7", "nothing"):
        with pytest.raises(NoteTextError) as missing:
            resolve_section(body, address)
        assert missing.value.code == "SECTION_NOT_FOUND"


@pytest.mark.parametrize(
    ("query", "heading"),
    [
        ("миграц*", "Второй"),
        ("any:1 absent target", "Второй"),
        ('"target  phrase"', "Второй"),
        ("body:target tag:work", "Второй"),
        ("-target title:target tag:target", None),
        ("arget", None),
    ],
)
def test_search_excerpt_locates_the_matching_section(query: str, heading: str | None) -> None:
    body = "# First\n" + "filler " * 200 + "\n# Второй\nМиграция: target phrase\n"  # noqa: RUF001
    excerpt = search_excerpt(body, query)
    assert excerpt.get("section_heading") == heading
    assert len(excerpt["snippet"]) <= SNIPPET_CHARS + 2
    if heading:
        assert "target phrase" in excerpt["snippet"]


def test_search_excerpt_finds_words_in_scripts_without_spaces() -> None:
    assert search_excerpt("# A\nx\n# B\n我的会议记录\n", "会议")["section_heading"] == "B"


def test_edit_body_adds_lines_and_replaces_one_exact_match() -> None:
    assert edit_body("", append="x") == "x"
    assert edit_body("a\n", append="x") == "a\nx"
    assert edit_body("a.b", find=".", replace=r"\\1", prepend="p\n") == "p\na\\\\1b"
    with pytest.raises(NoteTextError) as overlapping:
        edit_body("aaa", find="aa", replace="")
    assert overlapping.value.code == "TEXT_AMBIGUOUS"
