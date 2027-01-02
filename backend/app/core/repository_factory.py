"""`RepositoryFactory` — resolves the active DB backend's repositories.

Reads `system_config.db.active` through `ConfigService` (STORY-003) and looks
up the matching builder in a registry dict (Factory + Open/Closed). A new DB
backend (e.g. Mongo, STORY-045) is added purely by:

1. A new module implementing `IUserRepository` that calls
   `register_user_repository("mongo")` on itself at import time.
2. One new entry in `_USER_REPOSITORY_MODULES` below.

`RepositoryFactory`'s resolution logic (`get_user_repository`) never changes
to support a new backend — no `if/elif` branch is ever added there.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module

from app.core.config import ConfigService, get_config_service
from app.domain.admin.repository import IAdminAuditLogRepository
from app.domain.billing.repository import (
    IInvoiceRepository,
    IPlanRepository,
    ISubscriptionRepository,
    IWebhookEventRepository,
)
from app.domain.chat.repository import IConversationRepository
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing.column_profile import ITabularProfileRepository
from app.domain.processing.tabular_store import ITabularStore
from app.domain.users.repository import IUserRepository

UserRepositoryBuilder = Callable[[], IUserRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
USER_REPOSITORY_REGISTRY: dict[str, UserRepositoryBuilder] = {}


def register_user_repository(
    backend: str,
) -> Callable[[UserRepositoryBuilder], UserRepositoryBuilder]:
    """Decorator registering `builder` as the `IUserRepository` factory for `backend`.

    Used by each concrete implementation module (e.g.
    `app.infrastructure.db.postgres.user_repository`) to self-register on
    import, keeping this module free of any infra imports itself.
    """

    def _decorator(builder: UserRepositoryBuilder) -> UserRepositoryBuilder:
        USER_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register a `IUserRepository` builder as a side effect of
#: being imported. Open/Closed: adding a new DB backend is one new string
#: here (+ the new module itself) — never a change to `RepositoryFactory`.
_USER_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.user_repository",
    "app.infrastructure.db.mongo.user_repository",
)


DocumentRepositoryBuilder = Callable[[], IDocumentRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
#: Mirrors `USER_REPOSITORY_REGISTRY` exactly (STORY-010, following STORY-004's
#: established pattern for a second repository family).
DOCUMENT_REPOSITORY_REGISTRY: dict[str, DocumentRepositoryBuilder] = {}


def register_document_repository(
    backend: str,
) -> Callable[[DocumentRepositoryBuilder], DocumentRepositoryBuilder]:
    """Decorator registering `builder` as the `IDocumentRepository` factory for `backend`.

    Used by each concrete implementation module (e.g.
    `app.infrastructure.db.postgres.document_repository`) to self-register on
    import, keeping this module free of any infra imports itself.
    """

    def _decorator(builder: DocumentRepositoryBuilder) -> DocumentRepositoryBuilder:
        DOCUMENT_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register a `IDocumentRepository` builder as a side effect
#: of being imported. Open/Closed: adding a new DB backend is one new string
#: here (+ the new module itself) — never a change to `RepositoryFactory`.
_DOCUMENT_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.document_repository",
    "app.infrastructure.db.mongo.document_repository",
)


ConversationRepositoryBuilder = Callable[[], IConversationRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
CONVERSATION_REPOSITORY_REGISTRY: dict[str, ConversationRepositoryBuilder] = {}


def register_conversation_repository(
    backend: str,
) -> Callable[[ConversationRepositoryBuilder], ConversationRepositoryBuilder]:
    """Decorator registering a builder as the `IConversationRepository` factory for `backend`."""

    def _decorator(builder: ConversationRepositoryBuilder) -> ConversationRepositoryBuilder:
        CONVERSATION_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `IConversationRepository` builder when imported.
_CONVERSATION_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.conversation_repository",
    "app.infrastructure.db.mongo.conversation_repository",
)


TabularProfileRepositoryBuilder = Callable[[], ITabularProfileRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
TABULAR_PROFILE_REPOSITORY_REGISTRY: dict[str, TabularProfileRepositoryBuilder] = {}


def register_tabular_profile_repository(
    backend: str,
) -> Callable[[TabularProfileRepositoryBuilder], TabularProfileRepositoryBuilder]:
    """Decorator registering a builder as the `ITabularProfileRepository` factory for `backend`."""

    def _decorator(builder: TabularProfileRepositoryBuilder) -> TabularProfileRepositoryBuilder:
        TABULAR_PROFILE_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `ITabularProfileRepository` builder when imported.
_TABULAR_PROFILE_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.tabular_profile_repository",
    "app.infrastructure.db.mongo.tabular_profile_repository",
)


TabularStoreBuilder = Callable[[], ITabularStore]

#: backend name (matches `system_config.db.active`) -> zero-arg builder. The
#: rows live in the same backend as the documents they belong to.
TABULAR_STORE_REGISTRY: dict[str, TabularStoreBuilder] = {}


def register_tabular_store(
    backend: str,
) -> Callable[[TabularStoreBuilder], TabularStoreBuilder]:
    """Decorator registering a builder as the `ITabularStore` factory for `backend`."""

    def _decorator(builder: TabularStoreBuilder) -> TabularStoreBuilder:
        TABULAR_STORE_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `ITabularStore` builder when imported.
_TABULAR_STORE_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.tabular_store",
    "app.infrastructure.db.mongo.tabular_store",
)


AdminAuditLogRepositoryBuilder = Callable[[], IAdminAuditLogRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY: dict[str, AdminAuditLogRepositoryBuilder] = {}


def register_admin_audit_log_repository(
    backend: str,
) -> Callable[[AdminAuditLogRepositoryBuilder], AdminAuditLogRepositoryBuilder]:
    """Decorator registering a builder as the `IAdminAuditLogRepository` factory for `backend`."""

    def _decorator(builder: AdminAuditLogRepositoryBuilder) -> AdminAuditLogRepositoryBuilder:
        ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `IAdminAuditLogRepository` builder when imported.
_ADMIN_AUDIT_LOG_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.admin_audit_log_repository",
    "app.infrastructure.db.mongo.admin_audit_log_repository",
)


PlanRepositoryBuilder = Callable[[], IPlanRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
PLAN_REPOSITORY_REGISTRY: dict[str, PlanRepositoryBuilder] = {}


def register_plan_repository(
    backend: str,
) -> Callable[[PlanRepositoryBuilder], PlanRepositoryBuilder]:
    """Decorator registering a builder as the `IPlanRepository` factory for `backend`."""

    def _decorator(builder: PlanRepositoryBuilder) -> PlanRepositoryBuilder:
        PLAN_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `IPlanRepository` builder when imported.
_PLAN_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.plan_repository",
    "app.infrastructure.db.mongo.plan_repository",
)


SubscriptionRepositoryBuilder = Callable[[], ISubscriptionRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
SUBSCRIPTION_REPOSITORY_REGISTRY: dict[str, SubscriptionRepositoryBuilder] = {}


def register_subscription_repository(
    backend: str,
) -> Callable[[SubscriptionRepositoryBuilder], SubscriptionRepositoryBuilder]:
    """Decorator registering a builder as the `ISubscriptionRepository` factory for `backend`."""

    def _decorator(builder: SubscriptionRepositoryBuilder) -> SubscriptionRepositoryBuilder:
        SUBSCRIPTION_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `ISubscriptionRepository` builder when imported.
_SUBSCRIPTION_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.subscription_repository",
    "app.infrastructure.db.mongo.subscription_repository",
)


InvoiceRepositoryBuilder = Callable[[], IInvoiceRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
INVOICE_REPOSITORY_REGISTRY: dict[str, InvoiceRepositoryBuilder] = {}


def register_invoice_repository(
    backend: str,
) -> Callable[[InvoiceRepositoryBuilder], InvoiceRepositoryBuilder]:
    """Decorator registering a builder as the `IInvoiceRepository` factory for `backend`."""

    def _decorator(builder: InvoiceRepositoryBuilder) -> InvoiceRepositoryBuilder:
        INVOICE_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `IInvoiceRepository` builder when imported.
_INVOICE_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.invoice_repository",
    "app.infrastructure.db.mongo.invoice_repository",
)


WebhookEventRepositoryBuilder = Callable[[], IWebhookEventRepository]

#: backend name (matches `system_config.db.active`) -> zero-arg builder.
WEBHOOK_EVENT_REPOSITORY_REGISTRY: dict[str, WebhookEventRepositoryBuilder] = {}


def register_webhook_event_repository(
    backend: str,
) -> Callable[[WebhookEventRepositoryBuilder], WebhookEventRepositoryBuilder]:
    """Decorator registering a builder as the `IWebhookEventRepository` factory for `backend`."""

    def _decorator(builder: WebhookEventRepositoryBuilder) -> WebhookEventRepositoryBuilder:
        WEBHOOK_EVENT_REPOSITORY_REGISTRY[backend] = builder
        return builder

    return _decorator


#: Modules that self-register an `IWebhookEventRepository` builder when imported.
_WEBHOOK_EVENT_REPOSITORY_MODULES: tuple[str, ...] = (
    "app.infrastructure.db.postgres.webhook_event_repository",
    "app.infrastructure.db.mongo.webhook_event_repository",
)


def _ensure_registered() -> None:
    for module_name in _USER_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _DOCUMENT_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _CONVERSATION_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _TABULAR_PROFILE_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _TABULAR_STORE_MODULES:
        import_module(module_name)
    for module_name in _ADMIN_AUDIT_LOG_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _PLAN_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _SUBSCRIPTION_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _INVOICE_REPOSITORY_MODULES:
        import_module(module_name)
    for module_name in _WEBHOOK_EVENT_REPOSITORY_MODULES:
        import_module(module_name)


def available_backends() -> set[str]:
    """The valid values of `system_config.db.active`: backends that have every repository."""
    _ensure_registered()
    return (
        USER_REPOSITORY_REGISTRY.keys()
        & DOCUMENT_REPOSITORY_REGISTRY.keys()
        & CONVERSATION_REPOSITORY_REGISTRY.keys()
        & TABULAR_PROFILE_REPOSITORY_REGISTRY.keys()
        & TABULAR_STORE_REGISTRY.keys()
        & ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY.keys()
        & PLAN_REPOSITORY_REGISTRY.keys()
        & SUBSCRIPTION_REPOSITORY_REGISTRY.keys()
        & INVOICE_REPOSITORY_REGISTRY.keys()
        & WEBHOOK_EVENT_REPOSITORY_REGISTRY.keys()
    )


class RepositoryFactory:
    """Resolves repositories for the currently-active DB backend."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get_user_repository(self) -> IUserRepository:
        """Return an `IUserRepository` for `system_config.db.active`.

        Raises:
            ValueError: if no repository is registered for the active backend.
        """
        db_section = await self._config_service.get("db")
        active = db_section.get("active", "postgres")
        try:
            builder = USER_REPOSITORY_REGISTRY[active]
        except KeyError as exc:
            known = sorted(USER_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No user repository registered for db backend {active!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_document_repository(self) -> IDocumentRepository:
        """Return an `IDocumentRepository` for `system_config.db.active`.

        Raises:
            ValueError: if no repository is registered for the active backend.
        """
        db_section = await self._config_service.get("db")
        active = db_section.get("active", "postgres")
        try:
            builder = DOCUMENT_REPOSITORY_REGISTRY[active]
        except KeyError as exc:
            known = sorted(DOCUMENT_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No document repository registered for db backend {active!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_conversation_repository(self) -> IConversationRepository:
        """Return an `IConversationRepository` for `system_config.db.active`.

        Raises:
            ValueError: if no repository is registered for the active backend.
        """
        db_section = await self._config_service.get("db")
        active = db_section.get("active", "postgres")
        try:
            builder = CONVERSATION_REPOSITORY_REGISTRY[active]
        except KeyError as exc:
            known = sorted(CONVERSATION_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No conversation repository registered for db backend {active!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_tabular_profile_repository(self) -> ITabularProfileRepository:
        """Return an `ITabularProfileRepository` for `system_config.db.active`.

        Raises:
            ValueError: if no repository is registered for the active backend.
        """
        db_section = await self._config_service.get("db")
        active = db_section.get("active", "postgres")
        try:
            builder = TABULAR_PROFILE_REPOSITORY_REGISTRY[active]
        except KeyError as exc:
            known = sorted(TABULAR_PROFILE_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No tabular profile repository registered for db backend {active!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_tabular_store(self) -> ITabularStore:
        """Return an `ITabularStore` for `system_config.db.active`.

        Raises:
            ValueError: if no store is registered for the active backend.
        """
        db_section = await self._config_service.get("db")
        active = db_section.get("active", "postgres")
        try:
            builder = TABULAR_STORE_REGISTRY[active]
        except KeyError as exc:
            known = sorted(TABULAR_STORE_REGISTRY)
            raise ValueError(
                f"No tabular store registered for db backend {active!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_admin_audit_log_repository(
        self, backend: str | None = None
    ) -> IAdminAuditLogRepository:
        """Return the `IAdminAuditLogRepository` of `backend`, by default the active one.

        Raises:
            ValueError: if no repository is registered for the backend.
        """
        if backend is None:
            db_section = await self._config_service.get("db")
            backend = db_section.get("active", "postgres")
        try:
            builder = ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY[backend]
        except KeyError as exc:
            known = sorted(ADMIN_AUDIT_LOG_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No admin audit log repository registered for db backend {backend!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_plan_repository(self, backend: str | None = None) -> IPlanRepository:
        """Return the `IPlanRepository` of `backend`, by default the active one.

        Raises:
            ValueError: if no repository is registered for the backend.
        """
        if backend is None:
            db_section = await self._config_service.get("db")
            backend = db_section.get("active", "postgres")
        try:
            builder = PLAN_REPOSITORY_REGISTRY[backend]
        except KeyError as exc:
            known = sorted(PLAN_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No plan repository registered for db backend {backend!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_subscription_repository(
        self, backend: str | None = None
    ) -> ISubscriptionRepository:
        """Return the `ISubscriptionRepository` of `backend`, by default the active one.

        Raises:
            ValueError: if no repository is registered for the backend.
        """
        if backend is None:
            db_section = await self._config_service.get("db")
            backend = db_section.get("active", "postgres")
        try:
            builder = SUBSCRIPTION_REPOSITORY_REGISTRY[backend]
        except KeyError as exc:
            known = sorted(SUBSCRIPTION_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No subscription repository registered for db backend {backend!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_invoice_repository(self, backend: str | None = None) -> IInvoiceRepository:
        """Return the `IInvoiceRepository` of `backend`, by default the active one.

        Raises:
            ValueError: if no repository is registered for the backend.
        """
        if backend is None:
            db_section = await self._config_service.get("db")
            backend = db_section.get("active", "postgres")
        try:
            builder = INVOICE_REPOSITORY_REGISTRY[backend]
        except KeyError as exc:
            known = sorted(INVOICE_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No invoice repository registered for db backend {backend!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()

    async def get_webhook_event_repository(
        self, backend: str | None = None
    ) -> IWebhookEventRepository:
        """Return the `IWebhookEventRepository` of `backend`, by default the active one.

        Raises:
            ValueError: if no repository is registered for the backend.
        """
        if backend is None:
            db_section = await self._config_service.get("db")
            backend = db_section.get("active", "postgres")
        try:
            builder = WEBHOOK_EVENT_REPOSITORY_REGISTRY[backend]
        except KeyError as exc:
            known = sorted(WEBHOOK_EVENT_REPOSITORY_REGISTRY)
            raise ValueError(
                f"No webhook event repository registered for db backend {backend!r}. "
                f"Known backends: {known}"
            ) from exc
        return builder()


@lru_cache
def get_repository_factory() -> RepositoryFactory:
    """Return the process-wide cached `RepositoryFactory` (Singleton-via-DI)."""
    return RepositoryFactory()
