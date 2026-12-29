"""Unit tests for `clean_text` (STORY-015)."""

from __future__ import annotations

import pytest

from app.domain.processing.cleaning import clean_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("one\r\ntwo\rthree", "one\ntwo\nthree"),
        ("a \t  b\u00a0c", "a b c"),
        ("line one   \n   line two", "line one\nline two"),
        ("para one\n\n\n \n\npara two", "para one\n\npara two"),
        ("page one\fpage two", "page one\n\npage two"),
        ("\ufeffnul\x00 and bell\x07", "nul and bell"),
        ("  \n padded \n ", "padded"),
        ("caf\u00e9 \u65e5\u672c\u8a9e", "caf\u00e9 \u65e5\u672c\u8a9e"),
        (" \n\t ", ""),
    ],
)
def test_clean_text(raw: str, expected: str) -> None:
    assert clean_text(raw) == expected
