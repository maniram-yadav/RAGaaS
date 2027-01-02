"""The contract of `ISubscriptionRepository`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
from uuid import UUID, uuid4

import pytest

from app.domain.billing import (
    Invoice,
    InvoiceStatus,
    ISubscriptionRepository,
    Subscription,
    SubscriptionNotFoundError,
    SubscriptionOwnerError,
    SubscriptionStatus,
)
from app.infrastructure.db.mongo.subscription_repository import MongoSubscriptionRepository
from app.infrastructure.db.postgres.subscription_repository import PostgresSubscriptionRepository
from tests.contract.backends import Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract

T0 = datetime(2026, 5, 1, 12, 30, 15, tzinfo=UTC)
SECOND = timedelta(seconds=1)


async def _subscription(backend: Backend, **overrides: object) -> Subscription:
    """A subscription to a stored plan, not saved yet. Postgres tests share a database."""
    values: dict[str, object] = {
        "org_id": f"org-{uuid4()}",
        "plan_id": overrides.get("plan_id") or await backend.create_plan(),
        "provider": "stripe",
        "provider_subscription_id": f"sub_{uuid4()}",
        "status": SubscriptionStatus.ACTIVE,
        "current_period_end": T0 + timedelta(days=30),
        "reported_at": T0,
        **overrides,
    }
    return Subscription(**values)  # type: ignore[arg-type]


class SubscriptionRepositoryContract(Contract):
    interface = ISubscriptionRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> ISubscriptionRepository:
        return backend.subscriptions

    async def test_a_subscription_is_kept_with_all_values(self, backend: Backend) -> None:
        given = await _subscription(
            backend, org_id=f"$org {uuid4()}", provider="$p", provider_subscription_id=f"${uuid4()}"
        )

        assert await backend.subscriptions.save(given) == given

        assert await backend.subscriptions.get(given.org_id, given.id) == given
        found = await backend.subscriptions.get_by_provider_id("$p", given.provider_subscription_id)
        assert found == given
        assert isinstance(found.status, SubscriptionStatus)
        assert await backend.subscriptions.list_by_org(given.org_id) == [given]

    @pytest.mark.parametrize("status", SubscriptionStatus)
    async def test_every_status_and_a_missing_period_end_are_kept(
        self, backend: Backend, status: SubscriptionStatus
    ) -> None:
        given = await _subscription(backend, status=status, current_period_end=None)
        await backend.subscriptions.save(given)
        assert await backend.subscriptions.get(given.org_id, given.id) == given

    async def test_a_newer_report_replaces_the_state_but_not_the_id(self, backend: Backend) -> None:
        first = await _subscription(backend, status=SubscriptionStatus.PENDING)
        await backend.subscriptions.save(first)
        newer = replace(
            first,
            id=uuid4(),
            plan_id=await backend.create_plan(),
            status=SubscriptionStatus.PAST_DUE,
            current_period_end=None,
            reported_at=T0 + SECOND,
        )

        stored = await backend.subscriptions.save(newer)

        assert stored == replace(newer, id=first.id)
        assert await backend.subscriptions.list_by_org(first.org_id) == [stored]

    async def test_an_older_report_changes_nothing(self, backend: Backend) -> None:
        current = await _subscription(backend, status=SubscriptionStatus.CANCELED)
        await backend.subscriptions.save(current)
        older = replace(
            current,
            id=uuid4(),
            plan_id=await backend.create_plan(),
            status=SubscriptionStatus.ACTIVE,
            current_period_end=None,
            reported_at=T0 - SECOND,
        )

        assert await backend.subscriptions.save(older) == current
        assert await backend.subscriptions.list_by_org(current.org_id) == [current]

    async def test_of_reports_with_the_same_time_the_last_saved_stays(
        self, backend: Backend
    ) -> None:
        first = await _subscription(backend, status=SubscriptionStatus.PENDING)
        await backend.subscriptions.save(first)

        stored = await backend.subscriptions.save(replace(first, status=SubscriptionStatus.ACTIVE))

        assert stored.status is SubscriptionStatus.ACTIVE

    @pytest.mark.parametrize(
        ("stored", "given", "replaced"),
        [
            (SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING, False),
            (SubscriptionStatus.CANCELED, SubscriptionStatus.PENDING, False),
            (SubscriptionStatus.CANCELED, SubscriptionStatus.ACTIVE, False),
            (SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELED, True),
            (SubscriptionStatus.PAST_DUE, SubscriptionStatus.ACTIVE, True),
            (SubscriptionStatus.ACTIVE, SubscriptionStatus.PAST_DUE, True),
        ],
    )
    async def test_of_reports_with_the_same_time_the_more_advanced_stays(
        self,
        backend: Backend,
        stored: SubscriptionStatus,
        given: SubscriptionStatus,
        replaced: bool,
    ) -> None:
        first = await _subscription(backend, status=stored)
        await backend.subscriptions.save(first)
        second = replace(first, status=given, current_period_end=None)

        result = await backend.subscriptions.save(second)

        assert result == (second if replaced else first)

    async def test_simultaneous_reports_with_the_same_time_keep_the_most_advanced(
        self, backend: Backend
    ) -> None:
        plan_id = await backend.create_plan()
        statuses = [
            SubscriptionStatus.CANCELED,
            SubscriptionStatus.PENDING,
            SubscriptionStatus.ACTIVE,
            SubscriptionStatus.PENDING,
        ]
        for _ in range(5):
            given = await _subscription(backend, plan_id=plan_id)
            await asyncio.gather(
                *(
                    backend.subscriptions.save(replace(given, id=uuid4(), status=status))
                    for status in statuses
                )
            )
            (stored,) = await backend.subscriptions.list_by_org(given.org_id)
            assert stored.status is SubscriptionStatus.CANCELED

    async def test_saving_twice_is_the_same_as_once(self, backend: Backend) -> None:
        given = await _subscription(backend)
        await backend.subscriptions.save(given)
        assert await backend.subscriptions.save(replace(given, id=uuid4())) == given
        assert await backend.subscriptions.list_by_org(given.org_id) == [given]

    async def test_the_newest_state_wins_in_any_order(self, backend: Backend) -> None:
        statuses = (
            SubscriptionStatus.PENDING,
            SubscriptionStatus.ACTIVE,
            SubscriptionStatus.CANCELED,
        )
        plan_id = await backend.create_plan()
        for order in permutations(range(3)):
            given = await _subscription(backend, plan_id=plan_id)
            for step in order:
                await backend.subscriptions.save(
                    replace(
                        given, id=uuid4(), status=statuses[step], reported_at=T0 + step * SECOND
                    )
                )
            (stored,) = await backend.subscriptions.list_by_org(given.org_id)
            assert (stored.status, stored.reported_at) == (statuses[2], T0 + 2 * SECOND), order

    async def test_simultaneous_reports_make_one_record_with_the_newest_state(
        self, backend: Backend
    ) -> None:
        plan_id = await backend.create_plan()
        for _ in range(5):
            given = await _subscription(backend, plan_id=plan_id)
            reports = [
                replace(
                    given,
                    id=uuid4(),
                    status=SubscriptionStatus.CANCELED if age == 0 else SubscriptionStatus.ACTIVE,
                    reported_at=T0 - age * SECOND,
                )
                for age in (3, 0, 2, 0, 1, 4)
            ]

            results = await asyncio.gather(*map(backend.subscriptions.save, reports))

            (stored,) = await backend.subscriptions.list_by_org(given.org_id)
            assert (stored.status, stored.reported_at) == (SubscriptionStatus.CANCELED, T0)
            assert {result.id for result in results} == {stored.id}

    async def test_a_subscription_never_moves_to_another_organization(
        self, backend: Backend
    ) -> None:
        given = await _subscription(backend)
        await backend.subscriptions.save(given)
        other_org = f"org-{uuid4()}"
        claimed = replace(
            given,
            id=uuid4(),
            org_id=other_org,
            status=SubscriptionStatus.CANCELED,
            reported_at=T0 + SECOND,
        )

        with pytest.raises(SubscriptionOwnerError):
            await backend.subscriptions.save(claimed)

        assert await backend.subscriptions.list_by_org(given.org_id) == [given]
        assert await backend.subscriptions.list_by_org(other_org) == []

    async def test_providers_may_use_the_same_id(self, backend: Backend) -> None:
        stripe = await _subscription(backend)
        other = replace(stripe, id=uuid4(), provider="paypal", org_id=f"org-{uuid4()}")
        await backend.subscriptions.save(stripe)
        await backend.subscriptions.save(other)

        find = backend.subscriptions.get_by_provider_id
        assert await find("stripe", stripe.provider_subscription_id) == stripe
        assert await find("paypal", stripe.provider_subscription_id) == other
        assert await find("razorpay", stripe.provider_subscription_id) is None
        assert await find("stripe", f"sub_{uuid4()}") is None

    async def test_the_list_has_the_last_reported_first_and_then_goes_by_id(
        self, backend: Backend
    ) -> None:
        org_id = f"org-{uuid4()}"
        # Ids on both sides of the sign bit, in case one is compared as a number.
        low, high = UUID(int=uuid4().int >> 1), UUID(int=uuid4().int | 1 << 127)
        expected = [
            await _subscription(backend, org_id=org_id, reported_at=T0 + SECOND),
            await _subscription(backend, org_id=org_id, id=low),
            await _subscription(backend, org_id=org_id, id=high),
            await _subscription(
                backend,
                org_id=org_id,
                reported_at=T0 - SECOND,
                status=SubscriptionStatus.CANCELED,
            ),
        ]
        for subscription in reversed(expected):
            await backend.subscriptions.save(subscription)

        assert await backend.subscriptions.list_by_org(org_id) == expected

    async def test_another_organization_sees_and_deletes_nothing(self, backend: Backend) -> None:
        given = await _subscription(backend)
        await backend.subscriptions.save(given)
        other_org = f"org-{uuid4()}"

        assert await backend.subscriptions.get(other_org, given.id) is None
        assert await backend.subscriptions.list_by_org(other_org) == []
        with pytest.raises(SubscriptionNotFoundError):
            await backend.subscriptions.delete(other_org, given.id)
        assert await backend.subscriptions.get(given.org_id, given.id) == given

    async def test_deleting_removes_the_subscription_and_its_invoices(
        self, backend: Backend
    ) -> None:
        org_id = f"org-{uuid4()}"
        deleted, kept = [
            await backend.subscriptions.save(await _subscription(backend, org_id=org_id))
            for _ in range(2)
        ]
        for owner in (deleted, kept):
            await backend.invoices.save(
                org_id, Invoice(owner.id, "in_1", 100, "EUR", InvoiceStatus.PAID, T0, T0)
            )

        await backend.subscriptions.delete(org_id, deleted.id)

        assert await backend.subscriptions.list_by_org(org_id) == [kept]
        assert await backend.count_invoices(deleted.id) == 0
        assert await backend.count_invoices(kept.id) == 1
        with pytest.raises(SubscriptionNotFoundError):
            await backend.subscriptions.delete(org_id, deleted.id)


class TestPostgresSubscriptionRepository(OnPostgres, SubscriptionRepositoryContract):
    implementation = PostgresSubscriptionRepository


class TestMongoSubscriptionRepository(OnMongo, SubscriptionRepositoryContract):
    implementation = MongoSubscriptionRepository
