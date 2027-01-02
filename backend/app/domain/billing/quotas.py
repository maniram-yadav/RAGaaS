"""Enforcing the quotas of plans while they are used, not only when they are paid (plan §4.8, §15).

`QuotaService` knows what an organization may use and what it has used. Uploads ask it
directly, and chat through `app.domain.billing.metering`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from app.domain.billing.entities import Plan
from app.domain.billing.errors import QuotaCheckError, QuotaExceededError
from app.domain.billing.payments import SubscriptionStatus
from app.domain.billing.repository import IPlanRepository, ISubscriptionRepository
from app.domain.chat.repository import IConversationRepository
from app.domain.ingestion.repository import IDocumentRepository

logger = logging.getLogger(__name__)

MAX_DOCS = "max_docs"
MAX_TOKENS_PER_MONTH = "max_tokens_per_month"

#: Subscriptions whose plan applies. Also while the provider retries a failed renewal
#: payment; if it gives up, it reports `SUSPENDED` or `CANCELED`.
_ENTITLING = frozenset(
    {SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE, SubscriptionStatus.PAST_DUE}
)


class ITokenUsage(ABC):
    """Counts the tokens of an organization per calendar month.

    The counts may get lost. `month` is the first moment of the month. Every method
    raises `QuotaCheckError` if the count can't be reached in time.
    """

    @abstractmethod
    async def get(self, org_id: str, month: datetime) -> int | None:
        """Return the count, or `None` if there is none (any more)."""

    @abstractmethod
    async def start(self, org_id: str, month: datetime, tokens: int) -> int:
        """Begin counting at `tokens`, unless there is a count, and return what it is now."""

    @abstractmethod
    async def add(self, org_id: str, month: datetime, tokens: int) -> None:
        """Add to the count atomically. Does nothing if there is none.

        Otherwise the count would begin with this message, and hide that the
        earlier ones are lost.
        """


class IUploadLock(ABC):
    """Lets only one upload of an organization at a time be counted and stored."""

    @abstractmethod
    def hold(self, org_id: str) -> AbstractAsyncContextManager[None]:
        """Wait for the organization's other uploads, also those in other processes.

        Entering raises `QuotaCheckError` if that takes too long or fails.
        """


@dataclass(frozen=True, slots=True)
class _Limit:
    value: int
    plan_name: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


class QuotaService:
    """Checks the usage of an organization against `Plan.quotas_json`.

    An organization has the plans of its running subscriptions. If there are several,
    the highest limit of each quota applies. Without one, it has the free plan. A quota
    that a plan doesn't name is unlimited.

    If no plans are stored at all, billing isn't set up and nothing is limited. If there
    are plans but no free one, an organization has to subscribe first.
    """

    def __init__(
        self,
        *,
        plans: IPlanRepository,
        subscriptions: ISubscriptionRepository,
        documents: IDocumentRepository,
        conversations: IConversationRepository,
        token_usage: ITokenUsage,
        upload_lock: IUploadLock,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        """Create the service.

        Args:
            plans: The plans with their quotas.
            subscriptions: Which plans an organization has.
            documents: What `max_docs` is checked against.
            conversations: From where a lost token count is restored.
            token_usage: What `max_tokens_per_month` is checked against.
            upload_lock: Keeps simultaneous uploads from exceeding `max_docs`.
            now: The current time in UTC.
        """
        self._plans = plans
        self._subscriptions = subscriptions
        self._documents = documents
        self._conversations = conversations
        self._token_usage = token_usage
        self._upload_lock = upload_lock
        self._now = now

    async def check_documents(self, org_id: str) -> None:
        """Return if the organization may store another document now.

        Raises:
            QuotaExceededError: if not.
            QuotaCheckError: if its plan is unknown.
        """
        await self._check_documents(org_id, await self._limit(org_id, MAX_DOCS))

    @asynccontextmanager
    async def document_slot(self, org_id: str) -> AsyncGenerator[None, None]:
        """Like `check_documents`, and no other upload can take the place meanwhile.

        Create the document inside, and do nothing slow there: the organization's
        other uploads wait.
        """
        limit = await self._limit(org_id, MAX_DOCS)
        if limit is None:
            yield
            return
        async with self._upload_lock.hold(org_id):
            await self._check_documents(org_id, limit)
            yield

    async def _check_documents(self, org_id: str, limit: _Limit | None) -> None:
        if limit is None or await self._documents.count_by_org(org_id) < limit.value:
            return
        raise QuotaExceededError(
            f"The document limit of your {limit.plan_name} plan ({limit.value:,}) is reached. "
            "Upgrade your plan, or delete documents you no longer need."
        )

    async def check_tokens(self, org_id: str) -> None:
        """Return if the organization has tokens left in this calendar month (UTC).

        What a message costs is only known afterwards. So one that starts below the limit
        is answered, and the limit can be exceeded by the messages running at that time.

        Raises:
            QuotaExceededError: if all are used.
            QuotaCheckError: if its plan or usage is unknown.
        """
        limit = await self._limit(org_id, MAX_TOKENS_PER_MONTH)
        if limit is None:
            return
        month = self._month()
        used = await self._token_usage.get(org_id, month)
        if used is None:
            stored = await self._conversations.tokens_used_since(org_id, month)
            used = await self._token_usage.start(org_id, month, stored)
        if used < limit.value:
            return
        reset = _next_month(month)
        raise QuotaExceededError(
            f"The monthly token limit of your {limit.plan_name} plan ({limit.value:,}) is used "
            f"up. Upgrade your plan, or wait until {reset.day} {reset:%B %Y} (UTC), "
            "when it starts again."
        )

    async def add_tokens(self, org_id: str, tokens: int) -> None:
        """Count used tokens. Failing to is only logged: what they paid for is already there."""
        try:
            await self._token_usage.add(org_id, self._month(), tokens)
        except QuotaCheckError as exc:
            logger.error("%d tokens of org %s were not counted: %s", tokens, org_id, exc)

    def _month(self) -> datetime:
        return self._now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    async def _limit(self, org_id: str, quota: str) -> _Limit | None:
        """The organization's limit, or `None` if it has none."""
        limits: list[_Limit] = []
        for plan in await self._plans_of(org_id):
            if quota not in plan.quotas_json:
                return None
            limits.append(_Limit(plan.quotas_json[quota], plan.name))
        return max(limits, key=lambda limit: limit.value) if limits else None

    async def _plans_of(self, org_id: str) -> list[Plan]:
        """The plans that apply. Empty if no plans are stored at all."""
        plan_ids = {
            subscription.plan_id
            for subscription in await self._subscriptions.list_by_org(org_id)
            if subscription.status in _ENTITLING
        }
        stored = await self._plans.list_all()
        if plan_ids:
            plans = [plan for plan in stored if plan.id in plan_ids]
            if len(plans) < len(plan_ids):
                raise QuotaCheckError(f"A plan that org {org_id} subscribed to isn't stored")
            return plans
        if not stored:
            logger.warning("No plans are stored, so no quotas are enforced")
            return []
        for plan in stored:
            if plan.price_cents <= 0:
                return [plan]
        raise QuotaExceededError("Your organization has no plan. Choose a plan to continue.")


def _next_month(month: datetime) -> datetime:
    if month.month == 12:
        return month.replace(year=month.year + 1, month=1)
    return month.replace(month=month.month + 1)
