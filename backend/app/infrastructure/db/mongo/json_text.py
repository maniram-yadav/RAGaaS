"""Stores free-form JSON as text, as the Postgres backend's `JSON` columns do.

BSON can't hold every JSON value unchanged: whole numbers are limited to 64 bits
and an object with the key `$ref` is read back as a database reference. Nothing
queries inside these fields.
"""

from __future__ import annotations

import json
from typing import Any


def to_json_text(value: Any) -> str | None:
    """`value` as JSON text; `None` stays `None`."""
    return None if value is None else json.dumps(value, ensure_ascii=False)


def from_json_text(text: str | None) -> Any:
    """The value that `to_json_text` was given."""
    return None if text is None else json.loads(text)
