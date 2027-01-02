"""Unit tests for `RepositoryFactory`'s registry-based resolution.

Uses fake `IUserRepository`/`IDocumentRepository` builders to prove the
Open/Closed acceptance criterion — "adding a new repository type requires
only a new registry entry" — without touching a real DB driver. The
end-to-end "real Postgres" proof lives in
`tests/integration/db/postgres/test_repository_factory.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

# Trigger "postgres" and "mongo" self-registration at import time (before the
# `_restore_registry`/`_restore_document_registry` autouse fixtures below take
# their baseline snapshot), so every test in this module starts from the same
# real registered state.
import app.infrastructure.db.mongo.admin_audit_log_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.conversation_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.document_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.invoice_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.plan_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.subscription_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.tabular_profile_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.tabular_store  # noqa: E402,F401
import app.infrastructure.db.mongo.user_repository  # noqa: E402,F401
import app.infrastructure.db.mongo.webhook_event_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.admin_audit_log_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.conversation_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.document_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.invoice_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.plan_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.subscription_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.tabular_profile_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.tabular_store  # noqa: E402,F401
import app.infrastructure.db.postgres.user_repository  # noqa: E402,F401
import app.infrastructure.db.postgres.webhook_event_repository  # noqa: E402,F401
from app.core.config import ConfigService
from app.core.repository_factory import (
    ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY,
    CONVERSATION_REPOSITORY_REGISTRY,
    DOCUMENT_REPOSITORY_REGISTRY,
    INVOICE_REPOSITORY_REGISTRY,
    PLAN_REPOSITORY_REGISTRY,
    SUBSCRIPTION_REPOSITORY_REGISTRY,
    TABULAR_PROFILE_REPOSITORY_REGISTRY,
    TABULAR_STORE_REGISTRY,
    USER_REPOSITORY_REGISTRY,
    WEBHOOK_EVENT_REPOSITORY_REGISTRY,
    RepositoryFactory,
    available_backends,
    register_admin_audit_log_repository,
    register_conversation_repository,
    register_document_repository,
    register_invoice_repository,
    register_plan_repository,
    register_subscription_repository,
    register_tabular_profile_repository,
    register_tabular_store,
    register_user_repository,
    register_webhook_event_repository,
)


class _FakeUserRepository:
    """Stand-in satisfying the shape of `IUserRepository` for this test."""


class _FakeDocumentRepository:
    """Stand-in satisfying the shape of `IDocumentRepository` for this test."""


class _FakeConfigService(ConfigService):
    """A `ConfigService` whose "db" section is fixed, without needing Mongo."""

    def __init__(self, active: str) -> None:
        super().__init__(collection=None)
        self._active = active

    async def get(self, section: str) -> dict[str, Any]:
        if section == "db":
            return {"active": self._active}
        return await super().get(section)


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    original = dict(USER_REPOSITORY_REGISTRY)
    yield
    USER_REPOSITORY_REGISTRY.clear()
    USER_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_document_registry() -> Iterator[None]:
    original = dict(DOCUMENT_REPOSITORY_REGISTRY)
    yield
    DOCUMENT_REPOSITORY_REGISTRY.clear()
    DOCUMENT_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_conversation_registry() -> Iterator[None]:
    original = dict(CONVERSATION_REPOSITORY_REGISTRY)
    yield
    CONVERSATION_REPOSITORY_REGISTRY.clear()
    CONVERSATION_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_tabular_profile_registry() -> Iterator[None]:
    original = dict(TABULAR_PROFILE_REPOSITORY_REGISTRY)
    yield
    TABULAR_PROFILE_REPOSITORY_REGISTRY.clear()
    TABULAR_PROFILE_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_tabular_store_registry() -> Iterator[None]:
    original = dict(TABULAR_STORE_REGISTRY)
    yield
    TABULAR_STORE_REGISTRY.clear()
    TABULAR_STORE_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_admin_audit_log_registry() -> Iterator[None]:
    original = dict(ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY)
    yield
    ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY.clear()
    ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_plan_registry() -> Iterator[None]:
    original = dict(PLAN_REPOSITORY_REGISTRY)
    yield
    PLAN_REPOSITORY_REGISTRY.clear()
    PLAN_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_subscription_registry() -> Iterator[None]:
    original = dict(SUBSCRIPTION_REPOSITORY_REGISTRY)
    yield
    SUBSCRIPTION_REPOSITORY_REGISTRY.clear()
    SUBSCRIPTION_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_webhook_event_registry() -> Iterator[None]:
    original = dict(WEBHOOK_EVENT_REPOSITORY_REGISTRY)
    yield
    WEBHOOK_EVENT_REPOSITORY_REGISTRY.clear()
    WEBHOOK_EVENT_REPOSITORY_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _restore_invoice_registry() -> Iterator[None]:
    original = dict(INVOICE_REPOSITORY_REGISTRY)
    yield
    INVOICE_REPOSITORY_REGISTRY.clear()
    INVOICE_REPOSITORY_REGISTRY.update(original)


def test_postgres_is_registered_by_default() -> None:
    # Constructing a factory triggers self-registration of known backends.
    RepositoryFactory(config_service=_FakeConfigService(active="postgres"))

    assert "postgres" in USER_REPOSITORY_REGISTRY


def test_register_user_repository_is_purely_additive() -> None:
    """Registering a new backend must not disturb the existing "postgres" entry."""
    RepositoryFactory(config_service=_FakeConfigService(active="postgres"))
    postgres_builder_before = USER_REPOSITORY_REGISTRY["postgres"]

    @register_user_repository("fake")
    def _build_fake() -> _FakeUserRepository:
        return _FakeUserRepository()

    assert USER_REPOSITORY_REGISTRY["postgres"] is postgres_builder_before
    assert USER_REPOSITORY_REGISTRY["fake"] is _build_fake


@pytest.mark.asyncio
async def test_get_user_repository_dispatches_by_active_backend() -> None:
    @register_user_repository("fake")
    def _build_fake() -> _FakeUserRepository:
        return _FakeUserRepository()

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    repo = await factory.get_user_repository()

    assert isinstance(repo, _FakeUserRepository)


@pytest.mark.asyncio
async def test_get_user_repository_raises_for_unregistered_backend() -> None:
    factory = RepositoryFactory(config_service=_FakeConfigService(active="does-not-exist"))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_user_repository()


def test_postgres_document_repository_is_registered_by_default() -> None:
    # Constructing a factory triggers self-registration of known backends.
    RepositoryFactory(config_service=_FakeConfigService(active="postgres"))

    assert "postgres" in DOCUMENT_REPOSITORY_REGISTRY


def test_register_document_repository_is_purely_additive() -> None:
    """Registering a new backend must not disturb the existing "postgres" entry."""
    RepositoryFactory(config_service=_FakeConfigService(active="postgres"))
    postgres_builder_before = DOCUMENT_REPOSITORY_REGISTRY["postgres"]

    @register_document_repository("fake")
    def _build_fake() -> _FakeDocumentRepository:
        return _FakeDocumentRepository()

    assert DOCUMENT_REPOSITORY_REGISTRY["postgres"] is postgres_builder_before
    assert DOCUMENT_REPOSITORY_REGISTRY["fake"] is _build_fake


@pytest.mark.asyncio
async def test_get_document_repository_dispatches_by_active_backend() -> None:
    @register_document_repository("fake")
    def _build_fake() -> _FakeDocumentRepository:
        return _FakeDocumentRepository()

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    repo = await factory.get_document_repository()

    assert isinstance(repo, _FakeDocumentRepository)


@pytest.mark.asyncio
async def test_get_document_repository_raises_for_unregistered_backend() -> None:
    factory = RepositoryFactory(config_service=_FakeConfigService(active="does-not-exist"))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_document_repository()


@pytest.mark.asyncio
async def test_get_conversation_repository_dispatches_by_active_backend() -> None:
    postgres_builder = CONVERSATION_REPOSITORY_REGISTRY["postgres"]
    fake = object()
    register_conversation_repository("fake")(lambda: fake)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_conversation_repository() is fake
    assert CONVERSATION_REPOSITORY_REGISTRY["postgres"] is postgres_builder


@pytest.mark.asyncio
async def test_get_conversation_repository_raises_for_unregistered_backend() -> None:
    factory = RepositoryFactory(config_service=_FakeConfigService(active="does-not-exist"))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_conversation_repository()


@pytest.mark.asyncio
async def test_get_tabular_profile_repository_dispatches_by_active_backend() -> None:
    postgres_builder = TABULAR_PROFILE_REPOSITORY_REGISTRY["postgres"]
    fake = object()
    register_tabular_profile_repository("fake")(lambda: fake)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_tabular_profile_repository() is fake
    assert TABULAR_PROFILE_REPOSITORY_REGISTRY["postgres"] is postgres_builder


@pytest.mark.asyncio
async def test_get_tabular_profile_repository_raises_for_unregistered_backend() -> None:
    factory = RepositoryFactory(config_service=_FakeConfigService(active="does-not-exist"))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_tabular_profile_repository()


@pytest.mark.asyncio
async def test_get_tabular_store_dispatches_by_active_backend() -> None:
    postgres_builder = TABULAR_STORE_REGISTRY["postgres"]
    fake = object()
    register_tabular_store("fake")(lambda: fake)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_tabular_store() is fake
    assert TABULAR_STORE_REGISTRY["postgres"] is postgres_builder


@pytest.mark.asyncio
async def test_get_tabular_store_raises_for_unregistered_backend() -> None:
    factory = RepositoryFactory(config_service=_FakeConfigService(active="does-not-exist"))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_tabular_store()


def test_every_family_has_the_same_backends() -> None:
    """A backend missing one would only fail once that repository is needed."""
    for registry in (
        USER_REPOSITORY_REGISTRY,
        DOCUMENT_REPOSITORY_REGISTRY,
        CONVERSATION_REPOSITORY_REGISTRY,
        TABULAR_PROFILE_REPOSITORY_REGISTRY,
        TABULAR_STORE_REGISTRY,
        ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY,
        PLAN_REPOSITORY_REGISTRY,
        SUBSCRIPTION_REPOSITORY_REGISTRY,
        INVOICE_REPOSITORY_REGISTRY,
        WEBHOOK_EVENT_REPOSITORY_REGISTRY,
    ):
        assert {"postgres", "mongo"} <= set(registry)


async def test_get_admin_audit_log_repository_dispatches_by_backend() -> None:
    active, other = object(), object()
    register_admin_audit_log_repository("fake")(lambda: active)  # type: ignore[arg-type,return-value]
    register_admin_audit_log_repository("other")(lambda: other)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_admin_audit_log_repository() is active
    assert await factory.get_admin_audit_log_repository("other") is other
    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_admin_audit_log_repository("does-not-exist")


async def test_get_plan_repository_dispatches_by_backend() -> None:
    active, other = object(), object()
    register_plan_repository("fake")(lambda: active)  # type: ignore[arg-type,return-value]
    register_plan_repository("other")(lambda: other)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_plan_repository() is active
    assert await factory.get_plan_repository("other") is other
    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_plan_repository("does-not-exist")


async def test_get_subscription_repository_dispatches_by_backend() -> None:
    active, other = object(), object()
    register_subscription_repository("fake")(lambda: active)  # type: ignore[arg-type,return-value]
    register_subscription_repository("other")(lambda: other)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_subscription_repository() is active
    assert await factory.get_subscription_repository("other") is other
    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_subscription_repository("does-not-exist")


async def test_get_webhook_event_repository_dispatches_by_backend() -> None:
    active, other = object(), object()
    register_webhook_event_repository("fake")(lambda: active)  # type: ignore[arg-type,return-value]
    register_webhook_event_repository("other")(lambda: other)  # type: ignore[arg-type,return-value]
    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_webhook_event_repository() is active
    assert await factory.get_webhook_event_repository("other") is other
    with pytest.raises(ValueError, match="No webhook event repository registered"):
        await factory.get_webhook_event_repository("does-not-exist")


async def test_get_invoice_repository_dispatches_by_backend() -> None:
    active, other = object(), object()
    register_invoice_repository("fake")(lambda: active)  # type: ignore[arg-type,return-value]
    register_invoice_repository("other")(lambda: other)  # type: ignore[arg-type,return-value]

    factory = RepositoryFactory(config_service=_FakeConfigService(active="fake"))

    assert await factory.get_invoice_repository() is active
    assert await factory.get_invoice_repository("other") is other
    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get_invoice_repository("does-not-exist")


def test_a_backend_without_every_repository_is_not_available() -> None:
    register_user_repository("half")(_FakeUserRepository)  # type: ignore[arg-type]

    assert available_backends() == {"postgres", "mongo"}
