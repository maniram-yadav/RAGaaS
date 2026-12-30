"""`TabularColumnProfile` and `ITabularProfileRepository` shape tests."""

from __future__ import annotations

import inspect
from dataclasses import fields
from uuid import UUID, uuid4

import pytest

from app.domain.processing import ITabularProfileRepository, TabularColumnProfile


def test_profile_has_the_fields_of_the_story() -> None:
    assert {field.name for field in fields(TabularColumnProfile)} == {
        "id",
        "document_id",
        "table_name",
        "column_name",
        "dtype",
        "description",
        "sample_values",
    }


def test_every_profile_gets_its_own_id() -> None:
    first, second = (
        TabularColumnProfile(
            document_id=uuid4(),
            table_name=None,
            column_name="amount",
            dtype="integer",
            description="Amount",
            sample_values=[1],
        )
        for _ in range(2)
    )

    assert isinstance(first.id, UUID)
    assert first.id != second.id


def test_itabularprofilerepository_is_abstract_with_two_methods() -> None:
    assert ITabularProfileRepository.__abstractmethods__ == {"bulk_create", "get_by_document"}
    with pytest.raises(TypeError):
        ITabularProfileRepository()  # type: ignore[abstract]


@pytest.mark.parametrize("method", ["bulk_create", "get_by_document"])
def test_org_id_is_a_required_argument(method: str) -> None:
    parameter = inspect.signature(getattr(ITabularProfileRepository, method)).parameters["org_id"]

    assert parameter.default is inspect.Parameter.empty
