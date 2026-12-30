"""Citation markers are resolved against the retrieved chunks (STORY-021)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.generation.citations import NO_SOURCES_NOTE, cite_sources
from app.domain.retrieval import RetrievedChunk


def _chunk(source: str, page: int | None = None) -> RetrievedChunk:
    return RetrievedChunk(uuid4(), uuid4(), "content", source, page, 0.9)


SOURCES = [_chunk("report.pdf", page=3), _chunk("notes.txt"), _chunk("other.txt")]


def _body(markdown: str) -> str:
    """The answer without its appended footer."""
    return cite_sources(markdown, SOURCES)[0].rsplit("\n\n## Sources", 1)[0]


def test_lists_only_cited_sources_under_their_prompt_numbers() -> None:
    markdown, citations = cite_sources("Later [3]. Earlier [1], again [1].", SOURCES)

    assert markdown == (
        "Later [3]. Earlier [1], again [1].\n\n"
        "## Sources\n\n- [1] `report.pdf`, page 3\n- [3] `other.txt`"
    )
    assert [(c.number, c.chunk) for c in citations] == [(1, SOURCES[0]), (3, SOURCES[2])]


def test_grouped_markers_are_split_and_unknown_ones_removed() -> None:
    assert _body("Both [1, 2]. Some [2,9]. None [7]. Zero [0].") == (
        "Both [1][2]. Some [2]. None. Zero."
    )


def test_code_links_and_years_are_not_citations() -> None:
    text = "`a[2]` ``b`[2]`` [2](https://example.com) [2024] [1]\n\n```\nc[2] d[9]\n```"

    markdown, citations = cite_sources(text, SOURCES)

    assert markdown.startswith(text)
    assert [c.number for c in citations] == [1]


def test_marker_at_line_start_does_not_become_a_link_definition() -> None:
    assert _body("[1]: report.pdf") == "[1] : report.pdf"


@pytest.mark.parametrize("text", ["The sources do not say.", "Revenue grew [7]."])
def test_uncited_answer_says_so(text: str) -> None:
    markdown, citations = cite_sources(text, SOURCES)

    assert markdown.endswith(f".\n\n{NO_SOURCES_NOTE}")
    assert citations == ()


def test_file_name_cannot_inject_markdown() -> None:
    source = _chunk("a`](http://evil)\n# Title.pdf")

    markdown, _ = cite_sources("Text [1]", [source])

    assert markdown.endswith("- [1] `a'](http://evil) # Title.pdf`")
