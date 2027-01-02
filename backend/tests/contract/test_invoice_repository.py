"""The contract of `IInvoiceRepository`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.domain.billing import (
    IInvoiceRepository,
    Invoice,
    InvoiceNotFoundError,
    InvoiceStatus,
    Subscription,
    SubscriptionNotFoundError,
    SubscriptionStatus,
)
from app.infrastructure.db.mongo.invoice_repository import MongoInvoiceRepository
from app.infrastructure.db.postgres.invoice_repository import PostgresInvoiceRepository
from tests.contract.backends import Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract

T0 = datetime(2026, 5, 1, 12, 30, 15, tzinfo=UTC)
SECOND = timedelta(seconds=1)


async def _subscription(backend: Backend) -> Subscription:
    """A stored subscription of a new organization. Postgres tests share a database."""
    return await backend.subscriptions.save(
        Subscription(
            org_id=f"org-{uuid4()}",
            plan_id=await backend.create_plan(),
            provider="stripe",
            provider_subscription_id=f"sub_{uuid4()}",
            status=SubscriptionStatus.ACTIVE,
            current_period_end=None,
            reported_at=T0,
        )
    )


def _invoice(subscription: Subscription, **overrides: object) -> Invoice:
    values: dict[str, object] = {
        "subscription_id": subscription.id,
        "provider_invoice_id": f"in_{uuid4()}",
        "amount": 2_900,
        "currency": "USD",
        "status": InvoiceStatus.OPEN,
        "issued_at": T0 - timedelta(days=1),
        "reported_at": T0,
        **overrides,
    }
    return Invoice(**values)  # type: ignore[arg-type]


class InvoiceRepositoryContract(Contract):
    interface = IInvoiceRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> IInvoiceRepository:
        return backend.invoices

    async def test_an_invoice_is_kept_with_all_values(self, backend: Backend) -> None:
        owner = await _subscription(backend)
        given = _invoice(owner, provider_invoice_id="$in.1", amount=2**40, currency="VND")

        assert await backend.invoices.save(owner.org_id, given) == given

        found = await backend.invoices.get(owner.org_id, given.id)
        assert found == given
        assert isinstance(found.status, InvoiceStatus)
        assert await backend.invoices.list_by_subscription(owner.org_id, owner.id) == [given]

    @pytest.mark.parametrize("status", InvoiceStatus)
    async def test_every_status_and_a_credit_are_kept(
        self, backend: Backend, status: InvoiceStatus
    ) -> None:
        owner = await _subscription(backend)
        given = _invoice(owner, status=status, amount=-500)
        await backend.invoices.save(owner.org_id, given)
        assert await backend.invoices.get(owner.org_id, given.id) == given

    async def test_a_newer_report_replaces_everything_but_the_ids(self, backend: Backend) -> None:
        owner = await _subscription(backend)
        first, other = _invoice(owner), _invoice(owner, issued_at=T0 - timedelta(days=9))
        await backend.invoices.save(owner.org_id, first)
        await backend.invoices.save(owner.org_id, other)
        newer = replace(
            first,
            id=uuid4(),
            amount=100,
            currency="EUR",
            status=InvoiceStatus.PAID,
            issued_at=T0,
            reported_at=T0 + SECOND,
        )

        stored = await backend.invoices.save(owner.org_id, newer)

        assert stored == replace(newer, id=first.id)
        listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
        assert listed == [stored, other]

    async def test_an_older_report_changes_nothing(self, backend: Backend) -> None:
        owner = await _subscription(backend)
        current = _invoice(owner, status=InvoiceStatus.PAID)
        await backend.invoices.save(owner.org_id, current)
        older = replace(
            current,
            id=uuid4(),
            amount=1,
            currency="EUR",
            status=InvoiceStatus.OPEN,
            issued_at=T0,
            reported_at=T0 - SECOND,
        )

        assert await backend.invoices.save(owner.org_id, older) == current
        listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
        assert listed == [current]

    async def test_of_reports_with_the_same_time_the_last_saved_stays(
        self, backend: Backend
    ) -> None:
        owner = await _subscription(backend)
        first = _invoice(owner)
        await backend.invoices.save(owner.org_id, first)

        stored = await backend.invoices.save(
            owner.org_id, replace(first, status=InvoiceStatus.PAID)
        )

        assert stored.status is InvoiceStatus.PAID

    @pytest.mark.parametrize(
        ("stored", "given", "replaced"),
        [
            (InvoiceStatus.OPEN, InvoiceStatus.DRAFT, False),
            (InvoiceStatus.PAID, InvoiceStatus.DRAFT, False),
            (InvoiceStatus.PAID, InvoiceStatus.OPEN, False),
            (InvoiceStatus.VOID, InvoiceStatus.OPEN, False),
            (InvoiceStatus.PAID, InvoiceStatus.UNCOLLECTIBLE, False),
            (InvoiceStatus.DRAFT, InvoiceStatus.OPEN, True),
            (InvoiceStatus.UNCOLLECTIBLE, InvoiceStatus.PAID, True),
        ],
    )
    async def test_of_reports_with_the_same_time_the_more_advanced_stays(
        self, backend: Backend, stored: InvoiceStatus, given: InvoiceStatus, replaced: bool
    ) -> None:
        owner = await _subscription(backend)
        first = _invoice(owner, status=stored)
        await backend.invoices.save(owner.org_id, first)
        second = replace(first, status=given, amount=1)

        result = await backend.invoices.save(owner.org_id, second)

        assert result == (second if replaced else first)

    async def test_simultaneous_reports_make_one_record_with_the_newest_state(
        self, backend: Backend
    ) -> None:
        owner = await _subscription(backend)
        for number in range(1, 6):
            given = _invoice(owner)
            reports = [
                replace(
                    given,
                    id=uuid4(),
                    status=InvoiceStatus.PAID if age == 0 else InvoiceStatus.OPEN,
                    reported_at=T0 - age * SECOND,
                )
                for age in (3, 0, 2, 0, 1, 4)
            ]

            results = await asyncio.gather(
                *(backend.invoices.save(owner.org_id, report) for report in reports)
            )

            assert await backend.count_invoices(owner.id) == number
            (invoice_id,) = {result.id for result in results}
            stored = await backend.invoices.get(owner.org_id, invoice_id)
            assert stored is not None
            assert (stored.status, stored.reported_at) == (InvoiceStatus.PAID, T0)

    async def test_simultaneous_reports_about_a_subscription_and_its_invoices_are_all_kept(
        self, backend: Backend
    ) -> None:
        owner = await _subscription(backend)
        invoices = [_invoice(owner) for _ in range(5)]
        newer = replace(owner, status=SubscriptionStatus.PAST_DUE, reported_at=T0 + SECOND)

        await asyncio.gather(
            backend.subscriptions.save(newer),
            *(backend.invoices.save(owner.org_id, invoice) for invoice in invoices),
        )

        assert await backend.subscriptions.get(owner.org_id, owner.id) == newer
        listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
        assert listed == sorted(invoices, key=lambda invoice: invoice.id)

    async def test_subscriptions_may_have_invoices_with_the_same_provider_id(
        self, backend: Backend
    ) -> None:
        """Two providers could use the same one."""
        owners = [await _subscription(backend), await _subscription(backend)]
        for owner in owners:
            given = _invoice(owner, provider_invoice_id="in_1")
            await backend.invoices.save(owner.org_id, given)
            listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
            assert listed == [given]

    async def test_the_list_has_the_last_issued_first_and_then_goes_by_id(
        self, backend: Backend
    ) -> None:
        owner = await _subscription(backend)
        # Ids on both sides of the sign bit, in case one is compared as a number.
        low, high = UUID(int=uuid4().int >> 1), UUID(int=uuid4().int | 1 << 127)
        expected = [
            _invoice(owner, issued_at=T0),
            _invoice(owner, id=low),
            _invoice(owner, id=high),
            _invoice(owner, issued_at=T0 - timedelta(days=30)),
        ]
        for invoice in reversed(expected):
            await backend.invoices.save(owner.org_id, invoice)

        assert await backend.invoices.list_by_subscription(owner.org_id, owner.id) == expected

    async def test_another_organization_can_do_nothing(self, backend: Backend) -> None:
        owner, other = await _subscription(backend), await _subscription(backend)
        given = _invoice(owner)
        await backend.invoices.save(owner.org_id, given)
        paid = replace(given, status=InvoiceStatus.PAID, reported_at=T0 + SECOND)

        assert await backend.invoices.get(other.org_id, given.id) is None
        assert await backend.invoices.list_by_subscription(other.org_id, owner.id) == []
        with pytest.raises(SubscriptionNotFoundError):
            await backend.invoices.save(other.org_id, paid)
        with pytest.raises(SubscriptionNotFoundError):
            await backend.invoices.save(other.org_id, _invoice(owner))
        with pytest.raises(InvoiceNotFoundError):
            await backend.invoices.delete(other.org_id, given.id)

        listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
        assert listed == [given]

    async def test_an_invoice_needs_an_existing_subscription(self, backend: Backend) -> None:
        owner = await _subscription(backend)
        await backend.subscriptions.delete(owner.org_id, owner.id)

        with pytest.raises(SubscriptionNotFoundError):
            await backend.invoices.save(owner.org_id, _invoice(owner))

        assert await backend.count_invoices(owner.id) == 0
        assert await backend.invoices.list_by_subscription(owner.org_id, owner.id) == []

    async def test_deleting_removes_only_that_invoice(self, backend: Backend) -> None:
        owner = await _subscription(backend)
        deleted, kept = _invoice(owner), _invoice(owner)
        for invoice in (deleted, kept):
            await backend.invoices.save(owner.org_id, invoice)

        await backend.invoices.delete(owner.org_id, deleted.id)

        assert await backend.invoices.get(owner.org_id, deleted.id) is None
        listed = await backend.invoices.list_by_subscription(owner.org_id, owner.id)
        assert listed == [kept]
        with pytest.raises(InvoiceNotFoundError):
            await backend.invoices.delete(owner.org_id, deleted.id)


class TestPostgresInvoiceRepository(OnPostgres, InvoiceRepositoryContract):
    implementation = PostgresInvoiceRepository


class TestMongoInvoiceRepository(OnMongo, InvoiceRepositoryContract):
    implementation = MongoInvoiceRepository
