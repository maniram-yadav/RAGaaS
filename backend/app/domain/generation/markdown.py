"""`MarkdownOutputParser` — validates and repairs the Markdown an LLM returns (plan §4.4).

Only mistakes that change how the answer renders are repaired, and only when the
intent is clear; anything else is returned as the model wrote it. Code blocks
are never modified.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from langchain_core.output_parsers import BaseOutputParser

from app.domain.generation.errors import InvalidMarkdownError

_LEADING_BLANK_LINES = re.compile(r"\A\s*\n")
_FENCE = re.compile(r"^(?P<indent>\s*)(?P<marker>`{3,}|~{3,})(?P<info>.*)$")
_MARKDOWN_WRAPPER = re.compile(r"^```(?:markdown|md)\s*$", re.IGNORECASE)
_HEADING = re.compile(r"^(?P<indent> {0,3})(?P<hashes>#+)(?P<space>[ \t]*)(?P<title>[^#\s].*)$")
_UNICODE_BULLET = re.compile(r"^(\s*)[•◦‣▪●]\s*")
_TIGHT_LIST_ITEM = re.compile(r"^(?P<marker>\s*(?:-|\d{1,9}[.)]))(?P<text>[^\W\d_].*)$")
_TABLE_LINE = re.compile(r"^\s*\|")
_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
_DELIMITER_CELL = re.compile(r"^:?-+:?$")


class MarkdownOutputParser(BaseOutputParser[str]):
    """Turns raw LLM text into well-formed Markdown.

    Repairs headings and list items missing the space after their marker,
    unicode bullets, tables with a missing or mismatched delimiter row, code
    blocks that are never closed, and answers wrapped in a Markdown code block.
    """

    def parse(self, text: str) -> str:
        """Return `text` as normalized Markdown.

        Raises:
            InvalidMarkdownError: if there is no content.
        """
        text = _LEADING_BLANK_LINES.sub("", text.replace("\r\n", "\n")).rstrip()
        lines = _unwrap(text.split("\n"))
        closing = _open_fence(lines)
        if closing is not None:
            lines.append(closing)

        blocks: list[str] = []
        table: list[str] = []
        for line, is_code in lines_with_code_flag(lines):
            if not is_code and _TABLE_LINE.match(line):
                table.append(line)
                continue
            if table:
                blocks.extend(_repair_table(table))
                if len(table) > 1 and line.strip() and "|" not in line:
                    # Text directly below a table would render as one more row.
                    blocks.append("")
                table = []
            blocks.append(line if is_code else _repair_line(line))
        blocks.extend(_repair_table(table))

        result = "\n".join(blocks).strip("\n")
        if not result.strip():
            raise InvalidMarkdownError("The model's answer has no content")
        return result

    @property
    def _type(self) -> str:
        return "markdown"


def lines_with_code_flag(lines: list[str]) -> Iterator[tuple[str, bool]]:
    """Yield each line and whether it belongs to a fenced code block (fences included)."""
    return zip(lines, _scan_fences(lines)[0], strict=True)


def _scan_fences(lines: list[str]) -> tuple[list[bool], str | None]:
    """Return which lines are code, and the line that would close a block left open."""
    is_code: list[bool] = []
    closing: str | None = None
    for line in lines:
        fence = _FENCE.match(line)
        if closing is not None:
            is_code.append(True)
            if fence and fence["marker"].startswith(closing.strip()) and not fence["info"].strip():
                closing = None
        # "```x```" on one line is inline code, not a block.
        elif fence and (fence["marker"][0] == "~" or "`" not in fence["info"]):
            is_code.append(True)
            closing = fence["indent"] + fence["marker"]
        else:
            is_code.append(False)
    return is_code, closing


def _open_fence(lines: list[str]) -> str | None:
    return _scan_fences(lines)[1]


def _unwrap(lines: list[str]) -> list[str]:
    """Remove a Markdown code block around the whole answer.

    An answer that merely starts with a Markdown sample is left alone: without
    its first and last line, its remaining fences no longer pair up.
    """
    if not _MARKDOWN_WRAPPER.match(lines[0]):
        return lines
    if _open_fence(lines) is not None and _open_fence(lines[1:]) is None:
        return lines[1:]  # cut off before the wrapper was closed
    if len(lines) > 1 and lines[-1].strip() == "```" and _open_fence(lines[1:-1]) is None:
        return lines[1:-1]
    return lines


def _repair_line(line: str) -> str:
    if not line.strip():
        return ""
    if heading := _HEADING.match(line):
        hashes, title = heading["hashes"], heading["title"]
        # A single "#" may start a hashtag or "#1", so it needs a capital letter.
        if heading["space"] or len(hashes) > 1 or _starts_sentence(title):
            return f"{heading['indent']}{hashes[:6]} {title}"
        return line
    line = _UNICODE_BULLET.sub(r"\1- ", line)
    item = _TIGHT_LIST_ITEM.match(line)
    if item and _starts_sentence(item["text"]):
        return f"{item['marker']} {item['text']}"
    return line


def _starts_sentence(text: str) -> bool:
    return text[0].isalpha() and not text[0].islower()


def _repair_table(lines: list[str]) -> list[str]:
    """Give a table a delimiter row and equally many cells in every row.

    Without a matching delimiter row a table renders as plain text, and cells
    beyond the header's width are silently dropped.
    """
    rows = [_cells(line) for line in lines]
    if len(rows) < 2:
        return lines
    has_delimiter = _is_delimiter(rows[1])
    if not has_delimiter:
        looks_like_table = all(
            len(row) > 1 and line.rstrip().endswith("|")
            for row, line in zip(rows, lines, strict=True)
        )
        if not looks_like_table:
            return lines
        rows.insert(1, [])

    width = max(len(row) for row in rows)
    if has_delimiter and all(len(row) == width for row in rows):
        return lines
    rows[1] += ["---"] * (width - len(rows[1]))
    indent = lines[0][: len(lines[0]) - len(lines[0].lstrip())]
    return [f"{indent}| {' | '.join(row + [''] * (width - len(row)))} |" for row in rows]


def _cells(line: str) -> list[str]:
    cells = [cell.strip() for cell in _UNESCAPED_PIPE.split(line.strip())[1:]]
    if len(cells) > 1 and not cells[-1]:
        cells.pop()  # the closing pipe
    return cells


def _is_delimiter(cells: list[str]) -> bool:
    return all(_DELIMITER_CELL.match(cell) for cell in cells)
