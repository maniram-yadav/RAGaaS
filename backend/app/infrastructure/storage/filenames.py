"""Turning an uploaded file's name into (part of) a stored object's name."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from uuid import uuid4

#: S3 and GCS limit an object's name to 1024 bytes, Azure to 1024 characters, and
#: `documents.storage_uri` holds 1024 characters.
_MAX_NAME_BYTES = 200

#: GCS refuses line breaks in a name, Azure other control characters, and file
#: systems at least the null character.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def sanitize_filename(filename: str) -> str:
    """Strip any directory components, so a crafted `filename` can't choose where it is stored.

    Control characters are replaced.
    """
    name = PurePosixPath(filename.replace("\\", "/")).name
    return _CONTROL_CHARACTERS.sub("_", name) or "file"


def new_object_name(filename: str) -> str:
    """A unique name for cloud storage.

    It ends in the (possibly shortened) filename, so the extension is kept.
    """
    name = sanitize_filename(filename).encode("utf-8", "replace")
    shortened = name[-_MAX_NAME_BYTES:].decode("utf-8", "ignore")
    return f"{uuid4().hex}_{shortened}"
