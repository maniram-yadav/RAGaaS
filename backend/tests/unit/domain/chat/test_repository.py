"""`IConversationRepository` shape and `ConversationNotFoundError` tests."""

from __future__ import annotations

import inspect
from uuid import uuid4

import pytest

from app.domain.chat import ConversationNotFoundError, IConversationRepository


def test_iconversationrepository_cannot_be_instantiated_directly() -> None:
    with pytest.raises(TypeError):
        IConversationRepository()  # type: ignore[abstract]


def test_iconversationrepository_declares_the_six_methods() -> None:
    assert IConversationRepository.__abstractmethods__ == {
        "create_conversation",
        "add_message",
        "get_conversation",
        "list_conversations",
        "tokens_used_since",
        "delete_conversation",
    }


@pytest.mark.parametrize(
    "method",
    [
        "add_message",
        "get_conversation",
        "list_conversations",
        "tokens_used_since",
        "delete_conversation",
    ],
)
def test_org_id_is_a_required_argument(method: str) -> None:
    parameter = inspect.signature(getattr(IConversationRepository, method)).parameters["org_id"]

    assert parameter.default is inspect.Parameter.empty


def test_conversation_not_found_error_carries_the_id() -> None:
    conversation_id = uuid4()

    error = ConversationNotFoundError(conversation_id)

    assert error.conversation_id == conversation_id
    assert str(conversation_id) in str(error)
