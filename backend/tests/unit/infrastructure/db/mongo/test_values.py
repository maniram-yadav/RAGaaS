"""How values are converted for MongoDB. The queries over them are in `tests/contract`."""

from __future__ import annotations

from typing import Any

import bson
import pytest

from app.infrastructure.db.mongo.json_text import from_json_text, to_json_text
from app.infrastructure.db.mongo.tabular_store import _decode, _encode, _encode_cell


@pytest.mark.parametrize(
    "value",
    [
        *(0, -1, 2**31, 2**63 - 1, -(2**63), 2**63, -(2**63) - 1, 10**34 - 1),
        *(0.0, -0.0, 2.0, 0.1, 0.30000000000000004, -1.5e-7, 5e-324, 1.7976931348623157e308),
        # Written without a fraction or with an exponent, but still floats.
        *(1e16, 1e22, 1.2345678901234567e16, 1.234567890123456e16, 1e34),
        *(True, False, None, "", "5", "$name"),
    ],
)
def test_cells_survive_bson_with_their_type(value: Any) -> None:
    document = bson.decode(bson.encode({"cell": _encode_cell(value)}))

    # `repr` tells `True` from `1`, `2.0` from `2` and `-0.0` from `0.0`.
    decoded = _decode(document["cell"])
    assert (type(decoded), repr(decoded)) == (type(value), repr(value))


def test_only_stored_numbers_are_limited_to_34_digits() -> None:
    with pytest.raises(ValueError, match="34 digits"):
        _encode_cell(10**34)

    assert _decode(_encode(10**40)) is not None  # A filter may still compare with it.


@pytest.mark.parametrize("value", [None, [], {}, {"$ref": {"a.b": 10**30}}, [1.0, True, "Île"]])
def test_json_text_round_trip(value: Any) -> None:
    text = to_json_text(value)

    assert (text is None) == (value is None)
    assert repr(from_json_text(text)) == repr(value)
