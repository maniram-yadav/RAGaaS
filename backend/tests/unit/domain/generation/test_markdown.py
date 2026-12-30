"""`MarkdownOutputParser`: repairs, and what it must leave alone (STORY-021).

`_types` parses with a real Markdown parser, so repairs are checked by what
they render as and not only by their text.
"""

from __future__ import annotations

import pytest
from markdown_it import MarkdownIt

from app.domain.generation import InvalidMarkdownError, MarkdownOutputParser


def _parse(text: str) -> str:
    return MarkdownOutputParser().parse(text)


def _types(markdown: str) -> list[str]:
    return [token.type for token in MarkdownIt("commonmark").enable("table").parse(markdown)]


WELL_FORMED = """\
# Results

Revenue grew **12%** [1], see `items[1]`.
A second line.

- North
  - Nested
- South

1. First
2. Second

| Region | Growth |
|:-------|-------:|
| North  | 12% |

```python
#comment
•x = "| a | b |"
-Item
```

> Quoted"""


def test_well_formed_markdown_is_unchanged() -> None:
    assert _parse(WELL_FORMED) == WELL_FORMED


@pytest.mark.parametrize("text", ["", " \n\n ", "```markdown\n```", "```markdown\n\n"])
def test_output_without_content_is_rejected(text: str) -> None:
    with pytest.raises(InvalidMarkdownError):
        _parse(text)


@pytest.mark.parametrize(
    ("text", "expected", "block"),
    [
        ("##Growth", "## Growth", "heading_open"),
        ("#Growth", "# Growth", "heading_open"),
        ("######## Growth", "###### Growth", "heading_open"),
        ("-Item", "- Item", "bullet_list_open"),
        ("• Item\n• other", "- Item\n- other", "bullet_list_open"),
        ("1.Item\n2.Other", "1. Item\n2. Other", "ordered_list_open"),
    ],
)
def test_headings_and_lists_are_repaired(text: str, expected: str, block: str) -> None:
    assert block not in _types(text)
    assert _parse(text) == expected
    assert block in _types(expected)


@pytest.mark.parametrize(
    "text",
    ["#1 in the market", "#hashtag", "-5 degrees", "-v is a flag", "1.5 million", "|x| is even"],
)
def test_ambiguous_text_is_left_alone(text: str) -> None:
    assert _parse(text) == text


def test_blank_edges_and_windows_newlines_are_normalized() -> None:
    assert _parse("\r\n\r\nOne\r\n  \r\nTwo  \r\n") == "One\n\nTwo"


@pytest.mark.parametrize(
    "text",
    [
        "| Region | Growth |\n| North | 12% |",  # no delimiter row
        "| Region | Growth |\n|---|\n| North | 12% |",  # delimiter row too short
    ],
)
def test_table_delimiter_row_is_repaired(text: str) -> None:
    assert "table_open" not in _types(text)

    result = _parse(text)

    assert result == "| Region | Growth |\n| --- | --- |\n| North | 12% |"
    assert "table_open" in _types(result)


def test_table_cells_beyond_the_header_are_not_lost() -> None:
    result = _parse("| Region |\n|:--|\n| North | 12% |\n| a \\| b |")

    assert result == "| Region |  |\n| :-- | --- |\n| North | 12% |\n| a \\| b |  |"


def test_text_directly_below_a_table_does_not_become_a_row() -> None:
    table = "| A | B |\n|---|---|\n| 1 | 2 |"

    result = _parse(f"{table}\nThat is all.")

    assert result == f"{table}\n\nThat is all."
    assert _types(result).count("tr_open") == 2


@pytest.mark.parametrize(
    ("text", "closing"),
    [("```python\nx = 1", "```"), ("~~~~\n~~~\nx", "~~~~"), ("- Run:\n  ```sh\n  ls", "  ```")],
)
def test_unclosed_code_block_is_closed(text: str, closing: str) -> None:
    assert _parse(text) == f"{text}\n{closing}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("```markdown\n# Title\n\nText\n```", "# Title\n\nText"),
        ("```md\nRun:\n```sh\nls\n```\n```", "Run:\n```sh\nls\n```"),
        ("```markdown\n# Title\n\nCut o", "# Title\n\nCut o"),
    ],
)
def test_answer_wrapped_in_a_markdown_block_is_unwrapped(text: str, expected: str) -> None:
    assert _parse(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "```markdown\n# Sample\n```\nThat makes a heading.",
        "```markdown\n# Sample\n```\nOr in Python:\n```python\nx = 1\n```",
        "```python\nx = 1\n```",
    ],
)
def test_answer_starting_with_a_code_block_is_not_unwrapped(text: str) -> None:
    assert _parse(text) == text
