"""`ITabularStore` and its query value objects: shape and validation."""

from __future__ import annotations

import inspect
import math

import pytest

from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)


def test_itabularstore_is_abstract_with_the_methods_of_the_story() -> None:
    assert ITabularStore.__abstractmethods__ == {"store_rows", "query_rows", "get_rows"}
    with pytest.raises(TypeError):
        ITabularStore()  # type: ignore[abstract]


@pytest.mark.parametrize("method", ["store_rows", "query_rows", "get_rows"])
@pytest.mark.parametrize("argument", ["org_id", "table_name"])
def test_org_and_table_are_required_arguments(method: str, argument: str) -> None:
    parameter = inspect.signature(getattr(ITabularStore, method)).parameters[argument]

    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize("value", [None, True])
def test_only_numbers_and_text_have_an_order(value: bool | None) -> None:
    RowFilter("paid", FilterOperator.EQ, value)
    with pytest.raises(ValueError, match="'lt' needs a number or text"):
        RowFilter("paid", FilterOperator.LT, value)


@pytest.mark.parametrize("value", [math.nan, math.inf])
def test_filter_values_are_finite(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        RowFilter("amount", FilterOperator.EQ, value)


def test_only_count_works_without_a_column() -> None:
    assert Aggregation(AggregateFunction.COUNT).column is None
    for function in (AggregateFunction.SUM, AggregateFunction.AVG):
        with pytest.raises(ValueError, match="needs a column"):
            Aggregation(function)
