"""Unit tests for the names of stored objects."""

from __future__ import annotations

from app.infrastructure.storage.filenames import new_object_name


def test_a_long_filename_is_shortened_but_keeps_its_extension() -> None:
    name = new_object_name("数" * 508 + ".csv")

    assert name.endswith("数.csv")
    assert len(name.encode()) <= 256


def test_control_characters_are_replaced() -> None:
    """GCS refuses line breaks in an object's name."""
    assert new_object_name("a\r\nb\x00\x7f\x85.txt").endswith("_a__b___.txt")


def test_names_are_unique() -> None:
    assert new_object_name("a.txt") != new_object_name("a.txt")
