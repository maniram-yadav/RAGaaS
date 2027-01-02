"""STORY-056: plan quotas at the upload and chat endpoints, over real databases and Redis.

Requests go through the process-wide factories, as in production. Only external services
are replaced: the LLM, embeddings, vector store and moderation. PII masking is a fake too,
since Windows blocks the real one; `tests/integration/chat` has it.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import redis.asyncio as redis
from httpx import AsyncClient, Response

from app.api import quotas
from app.api.chat import get_pii_masking_handler
from app.core.config import get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.billing import Plan, PlanInterval, Subscription, SubscriptionStatus
from app.infrastructure.auth.redis_token_blacklist import get_redis_client
from app.main import app
from tests.fakes import (
    EmailMaskingHandler,
    FakeEmbeddingProvider,
    FakeModerationProvider,
    InMemoryVectorStore,
    RoutedChatLLM,
)
from tests.integration.billing.test_billing import _account

FREE = Plan(
    uuid4(), "Free", 0, "USD", PlanInterval.MONTH, {"max_docs": 2, "max_tokens_per_month": 60}
)
PRO = Plan(
    uuid4(), "Pro", 2_900, "USD", PlanInterval.MONTH, {"max_docs": 3, "max_tokens_per_month": 900}
)

QUESTION = "How did revenue do?"
CHAT = ["/api/chat/message", "/api/chat/message/stream"]


@pytest.fixture(params=["postgres", "mongo"], autouse=True)
async def database(request: pytest.FixtureRequest, client: AsyncClient) -> None:
    """Every test runs on both databases, with the plans above."""
    await get_config_service().set("db", {"active": request.param})
    plans = await get_repository_factory().get_plan_repository()
    for plan in (FREE, PRO):
        await plans.add_if_missing(plan)


@pytest.fixture(autouse=True)
def llm(client: AsyncClient) -> RoutedChatLLM:
    llm = RoutedChatLLM()
    for dependency, product in {
        get_llm_provider_factory: llm,
        get_embedding_provider_factory: FakeEmbeddingProvider(),
        get_vector_store_factory: InMemoryVectorStore(),
        get_moderation_provider_factory: FakeModerationProvider(),
    }.items():
        factory = SimpleNamespace(get=AsyncMock(return_value=product))
        app.dependency_overrides[dependency] = lambda factory=factory: factory
    app.dependency_overrides[get_pii_masking_handler] = EmailMaskingHandler
    return llm


@pytest.fixture
def org_id() -> str:
    return f"org-{uuid4()}"


@pytest.fixture
async def headers(client: AsyncClient, org_id: str) -> dict[str, str]:
    return await _account(client, org_id)


async def _upload(client: AsyncClient, headers: dict[str, str]) -> Response:
    return await client.post(
        "/api/documents/upload", files={"file": ("a.txt", b"Hello")}, headers=headers
    )


async def _ask(client: AsyncClient, headers: dict[str, str], url: str = CHAT[0]) -> Response:
    return await client.post(url, json={"message": QUESTION}, headers=headers)


async def _subscribe(org_id: str, status: SubscriptionStatus, at: datetime) -> None:
    """What a webhook of the payment provider stores."""
    subscriptions = await get_repository_factory().get_subscription_repository()
    await subscriptions.save(
        Subscription(org_id, PRO.id, "stripe", f"sub-{org_id}", status, None, at)
    )


def _count_key(org_id: str) -> str:
    return f"billing:tokens:{{{org_id}}}:{datetime.now(UTC):%Y-%m}"


def _files(directory: Path) -> int:
    return len(list(directory.glob("*")))


async def test_uploads_beyond_the_quota_are_refused(
    client: AsyncClient, headers: dict[str, str], local_directory: Path
) -> None:
    """The story's first integration test."""
    first, second = await _upload(client, headers), await _upload(client, headers)
    assert (first.status_code, second.status_code) == (201, 201)

    refused = await _upload(client, headers)

    assert refused.status_code == 402
    assert refused.json() == {
        "detail": "The document limit of your Free plan (2) is reached. "
        "Upgrade your plan, or delete documents you no longer need.",
        "code": "quota_exceeded",
    }
    assert len((await client.get("/api/documents", headers=headers)).json()) == 2
    assert _files(local_directory) == 2

    # Another organization isn't affected, and deleting makes room.
    assert (await _upload(client, await _account(client, f"org-{uuid4()}"))).status_code == 201
    url = f"/api/documents/{first.json()['id']}"
    assert (await client.delete(url, headers=headers)).status_code == 204
    assert (await _upload(client, headers)).status_code == 201


async def test_simultaneous_uploads_cannot_exceed_the_quota(
    client: AsyncClient, headers: dict[str, str], local_directory: Path
) -> None:
    responses = await asyncio.gather(*(_upload(client, headers) for _ in range(8)))

    assert Counter(r.status_code for r in responses) == {201: 2, 402: 6}
    assert len((await client.get("/api/documents", headers=headers)).json()) == 2
    assert _files(local_directory) == 2


async def test_a_subscription_raises_the_quota_until_it_ends(
    client: AsyncClient, headers: dict[str, str], org_id: str
) -> None:
    for _ in range(2):
        await _upload(client, headers)
    assert (await _upload(client, headers)).status_code == 402
    bought = datetime.now(UTC).replace(microsecond=0)

    await _subscribe(org_id, SubscriptionStatus.ACTIVE, bought)
    assert (await _upload(client, headers)).status_code == 201
    assert "Pro plan (3)" in (await _upload(client, headers)).json()["detail"]

    await _subscribe(org_id, SubscriptionStatus.CANCELED, bought)
    assert "Free plan (2)" in (await _upload(client, headers)).json()["detail"]


@pytest.mark.parametrize("url", CHAT)
async def test_messages_beyond_the_token_quota_are_refused(
    client: AsyncClient, headers: dict[str, str], org_id: str, llm: RoutedChatLLM, url: str
) -> None:
    """The story's second integration test. Both kinds of route use the same count."""
    answered = await _ask(client, headers, url)
    assert answered.status_code == (201 if url == CHAT[0] else 200), answered.text
    used = int(await get_redis_client().get(_count_key(org_id)) or 0)
    # Classifying the message counts too, and not only the answer's 42.
    assert used > FREE.quotas_json["max_tokens_per_month"] > 42
    asked = len(llm.prompts)

    for other in CHAT:
        refused = await _ask(client, headers, other)
        assert refused.status_code == 402
        assert refused.json()["code"] == "quota_exceeded"
        assert refused.json()["detail"].startswith(
            "The monthly token limit of your Free plan (60) is used up. Upgrade your plan, or wait"
        )

    assert len(llm.prompts) == asked
    conversations = await client.get("/api/conversations", headers=headers)
    assert len(conversations.json()) == 1
    # Another organization isn't affected, and a larger plan applies at once.
    assert (await _ask(client, await _account(client, f"org-{uuid4()}"))).status_code == 201
    await _subscribe(org_id, SubscriptionStatus.ACTIVE, datetime.now(UTC))
    assert (await _ask(client, headers)).status_code == 201


async def test_deleting_the_conversation_gives_no_tokens_back(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    conversation = (await _ask(client, headers)).json()["conversation_id"]
    deleted = await client.delete(f"/api/conversations/{conversation}", headers=headers)
    assert deleted.status_code == 204

    assert (await _ask(client, headers)).status_code == 402


async def test_a_count_lost_in_redis_is_restored_from_the_answers(
    client: AsyncClient, headers: dict[str, str], org_id: str
) -> None:
    for _ in range(2):  # 42 tokens of each answer are stored, and the limit is 60.
        await get_redis_client().delete(_count_key(org_id))
        assert (await _ask(client, headers)).status_code == 201

    await get_redis_client().delete(_count_key(org_id))

    assert (await _ask(client, headers)).status_code == 402
    assert await get_redis_client().get(_count_key(org_id)) == "84"


async def test_a_user_without_an_organization_has_quotas_too(client: AsyncClient) -> None:
    headers = await _account(client, None)

    statuses = [(await _upload(client, headers)).status_code for _ in range(3)]

    assert statuses == [201, 201, 402]


async def test_without_redis_nothing_is_let_through(
    client: AsyncClient,
    headers: dict[str, str],
    llm: RoutedChatLLM,
    local_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unreachable = redis.from_url("redis://127.0.0.1:1/0", decode_responses=True)
    monkeypatch.setattr(quotas, "get_redis_client", lambda: unreachable)

    for response in (
        await _upload(client, headers),
        *[await _ask(client, headers, url) for url in CHAT],
    ):
        assert response.status_code == 503
        assert response.json()["detail"] == (
            "Your plan's limits could not be checked. Please try again."
        )
    assert llm.prompts == []
    assert _files(local_directory) == 0
