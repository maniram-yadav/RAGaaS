"""`QuotaService` over in-memory fakes (STORY-056): which limit applies, and what counts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.domain.billing import (
    Plan,
    PlanInterval,
    QuotaCheckError,
    QuotaExceededError,
    QuotaService,
    Subscription,
    SubscriptionStatus,
)
from app.domain.chat import Conversation, Message, MessageRole
from app.domain.ingestion.entities import Document
from tests.fakes import (
    InMemoryConversationRepository,
    InMemoryDocumentRepository,
    InMemoryPlanRepository,
    InMemorySubscriptionRepository,
    InMemoryTokenUsage,
    InMemoryUploadLock,
)

ORG = "org-1"
JANUARY = datetime(2027, 1, 1, tzinfo=UTC)


def _plan(name: str, price: int, **quotas: int) -> Plan:
    return Plan(uuid4(), name, price, "USD", PlanInterval.MONTH, quotas)


FREE = _plan("Free", 0, max_docs=2, max_tokens_per_month=100)
PRO = _plan("Pro", 2_900, max_docs=4, max_tokens_per_month=5_000)
WIDE = _plan("Wide", 3_900, max_docs=9, max_tokens_per_month=300)
OPEN = _plan("Open", 9_900, max_tokens_per_month=7)


class World:
    """The service and what is stored."""

    def __init__(self) -> None:
        self.now = JANUARY + timedelta(days=14, hours=3)
        self.plans = InMemoryPlanRepository(FREE, PRO, WIDE, OPEN)
        self.subscriptions = InMemorySubscriptionRepository()
        self.documents = InMemoryDocumentRepository()
        self.conversations = InMemoryConversationRepository()
        self.usage = InMemoryTokenUsage()
        self.service = QuotaService(
            plans=self.plans,
            subscriptions=self.subscriptions,
            documents=self.documents,
            conversations=self.conversations,
            token_usage=self.usage,
            upload_lock=InMemoryUploadLock(),
            now=lambda: self.now,
        )

    def subscribe(
        self,
        plan_id: UUID,
        status: SubscriptionStatus = SubscriptionStatus.ACTIVE,
        org_id: str = ORG,
    ) -> None:
        self.subscriptions.stored.append(
            Subscription(org_id, plan_id, "stripe", str(uuid4()), status, None, self.now)
        )

    async def store_documents(self, count: int, org_id: str = ORG) -> None:
        for _ in range(count):
            await self.documents.create(Document(org_id, "a.txt", ".txt", "x", uuid4()))

    async def store_answer(self, tokens: int | None, at: datetime, org_id: str = ORG) -> None:
        conversation = await self.conversations.create_conversation(
            Conversation(org_id, uuid4(), "T")
        )
        await self.conversations.add_message(
            org_id,
            Message(
                conversation.id, MessageRole.ASSISTANT, "A", tokens_used=tokens, created_at=at
            ),
        )

    async def document_limit(self) -> int:
        """How many documents the organization can store, found by trying."""
        for count in range(20):
            try:
                await self.service.check_documents(ORG)
            except QuotaExceededError:
                return count
            await self.store_documents(1)
        raise AssertionError("No limit")


@pytest.fixture
def world() -> World:
    return World()


# --- Which plan applies


async def test_without_a_subscription_the_free_plan_applies(world: World) -> None:
    assert await world.document_limit() == 2


@pytest.mark.parametrize(
    ("status", "limit"),
    [
        (SubscriptionStatus.PENDING, 2),
        (SubscriptionStatus.TRIALING, 4),
        (SubscriptionStatus.ACTIVE, 4),
        (SubscriptionStatus.PAST_DUE, 4),
        (SubscriptionStatus.SUSPENDED, 2),
        (SubscriptionStatus.CANCELED, 2),
    ],
)
async def test_only_running_subscriptions_count(
    world: World, status: SubscriptionStatus, limit: int
) -> None:
    world.subscribe(PRO.id, status)

    assert await world.document_limit() == limit


async def test_another_orgs_subscription_and_usage_dont_count(world: World) -> None:
    world.subscribe(PRO.id, org_id="org-2")
    await world.store_documents(5, org_id="org-2")

    assert await world.document_limit() == 2


async def test_of_several_subscriptions_the_highest_limit_of_each_quota_applies(
    world: World,
) -> None:
    world.subscribe(PRO.id)
    world.subscribe(WIDE.id)
    world.usage.counts[ORG, JANUARY] = 4_999

    assert await world.document_limit() == 9
    await world.service.check_tokens(ORG)


async def test_a_quota_the_plan_does_not_name_is_unlimited(world: World) -> None:
    world.subscribe(OPEN.id)
    await world.store_documents(50)

    await world.service.check_documents(ORG)
    async with world.service.document_slot(ORG):
        pass


async def test_without_any_plans_nothing_is_limited(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.plans.stored.clear()
    world.usage.error = AssertionError("must not be asked")
    await world.store_documents(50)

    await world.service.check_documents(ORG)
    await world.service.check_tokens(ORG)

    assert "no quotas are enforced" in caplog.text


async def test_if_every_plan_costs_money_one_has_to_be_chosen(world: World) -> None:
    world.plans.stored = [PRO]

    for check in (world.service.check_documents, world.service.check_tokens):
        with pytest.raises(QuotaExceededError, match="Choose a plan"):
            await check(ORG)


async def test_a_subscription_to_an_unknown_plan_is_not_guessed(world: World) -> None:
    world.subscribe(uuid4())

    with pytest.raises(QuotaCheckError):
        await world.service.check_documents(ORG)


# --- Documents


async def test_the_refusal_of_a_document_says_what_to_do(world: World) -> None:
    await world.store_documents(2)

    with pytest.raises(QuotaExceededError) as error:
        await world.service.check_documents(ORG)

    assert str(error.value) == (
        "The document limit of your Free plan (2) is reached. "
        "Upgrade your plan, or delete documents you no longer need."
    )


async def test_simultaneous_uploads_cannot_exceed_the_limit(world: World) -> None:
    async def upload() -> bool:
        try:
            async with world.service.document_slot(ORG):
                await asyncio.sleep(0)
                await world.store_documents(1)
        except QuotaExceededError:
            return False
        return True

    stored = await asyncio.gather(*(upload() for _ in range(10)))

    assert stored.count(True) == await world.documents.count_by_org(ORG) == 2


# --- Tokens


async def test_tokens_are_refused_from_the_limit_on(world: World) -> None:
    await world.service.check_tokens(ORG)
    await world.service.add_tokens(ORG, 99)
    await world.service.check_tokens(ORG)
    await world.service.add_tokens(ORG, 1)

    with pytest.raises(QuotaExceededError) as error:
        await world.service.check_tokens(ORG)

    assert str(error.value) == (
        "The monthly token limit of your Free plan (100) is used up. "
        "Upgrade your plan, or wait until 1 February 2027 (UTC), when it starts again."
    )


async def test_every_month_starts_again_also_the_year(world: World) -> None:
    world.now = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    await world.store_answer(100, world.now)
    with pytest.raises(QuotaExceededError, match="1 January 2027"):
        await world.service.check_tokens(ORG)

    world.now = JANUARY

    await world.service.check_tokens(ORG)


async def test_a_lost_count_is_restored_from_the_stored_answers(world: World) -> None:
    await world.store_answer(1_000, JANUARY - timedelta(seconds=1))
    await world.store_answer(1_000, world.now, org_id="org-2")
    await world.store_answer(None, world.now)
    await world.store_answer(60, JANUARY)
    await world.service.check_tokens(ORG)
    assert world.usage.counts[ORG, JANUARY] == 60

    await world.store_answer(40, world.now)
    world.usage.counts.clear()

    with pytest.raises(QuotaExceededError):
        await world.service.check_tokens(ORG)


async def test_tokens_are_not_checked_if_the_count_cannot_be_reached(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.usage.error = QuotaCheckError("down")

    with pytest.raises(QuotaCheckError):
        await world.service.check_tokens(ORG)
    await world.service.add_tokens(ORG, 5)

    assert "5 tokens of org org-1 were not counted: down" in caplog.text
