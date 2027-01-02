"""The contract of `IWebhookEventRepository`."""

from __future__ import annotations

import asyncio
from uuid import uuid4

from tests.contract.backends import Backend, OnMongo, OnPostgres


class WebhookEventRepositoryContract:
    async def test_an_event_is_remembered_for_its_provider_only(self, backend: Backend) -> None:
        event_id = f"evt_{uuid4()}"
        assert await backend.webhook_events.is_processed("stripe", event_id) is False

        await backend.webhook_events.mark_processed("stripe", event_id)

        assert await backend.webhook_events.is_processed("stripe", event_id) is True
        assert await backend.webhook_events.is_processed("paypal", event_id) is False
        assert await backend.webhook_events.is_processed("stripe", f"evt_{uuid4()}") is False

    async def test_remembering_an_event_again_is_no_error(self, backend: Backend) -> None:
        event_id = f"evt_{uuid4()}"
        mark = backend.webhook_events.mark_processed

        await asyncio.gather(*(mark("stripe", event_id) for _ in range(5)))
        await mark("stripe", event_id)

        assert await backend.webhook_events.is_processed("stripe", event_id) is True


class TestPostgresWebhookEventRepository(OnPostgres, WebhookEventRepositoryContract):
    pass


class TestMongoWebhookEventRepository(OnMongo, WebhookEventRepositoryContract):
    pass
