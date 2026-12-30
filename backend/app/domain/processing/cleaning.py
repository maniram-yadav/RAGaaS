"""Text cleaning applied before splitting (STORY-015, plan §4.2).

`CLEANING_STEPS` is an ordered chain of small `str -> str` steps: a new
cleaning rule is one new function + one entry, never an edit to `clean_text`.
"""

from __future__ import annotations

import re
from collections.abc import Callable

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0e-\x1f\x7f\ufeff]")
_HORIZONTAL_WHITESPACE = re.compile(r"[^\S\n]+")
_SPACE_AROUND_NEWLINE = re.compile(r" ?\n ?")
_EXTRA_BLANK_LINES = re.compile(r"\n{3,}")


def _normalize_line_breaks(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("\f", "\n\n").replace("\v", "\n")


def _strip_control_characters(text: str) -> str:
    return _CONTROL_CHARACTERS.sub("", text)


def _collapse_spaces(text: str) -> str:
    return _SPACE_AROUND_NEWLINE.sub("\n", _HORIZONTAL_WHITESPACE.sub(" ", text))


def _collapse_blank_lines(text: str) -> str:
    """Keep at most one blank line — paragraph breaks still guide the splitter."""
    return _EXTRA_BLANK_LINES.sub("\n\n", text)


CLEANING_STEPS: tuple[Callable[[str], str], ...] = (
    _normalize_line_breaks,
    _strip_control_characters,
    _collapse_spaces,
    _collapse_blank_lines,
    str.strip,
)


def clean_text(text: str) -> str:
    """Run `text` through every cleaning step, in order."""
    for step in CLEANING_STEPS:
        text = step(text)
    return text
