"""Turning an uploaded file's name into part of a stored object's name."""

from __future__ import annotations

from pathlib import PurePosixPath


def sanitize_filename(filename: str) -> str:
    """Strip any directory components, so a crafted `filename` can't choose where it is stored."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    return name or "file"
