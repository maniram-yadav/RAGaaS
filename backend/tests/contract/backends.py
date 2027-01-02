"""The database backends the repository contracts run against.

A contract is a class with the tests of one interface, which takes everything
from the fixture `backend`. It runs against a backend by a subclass that mixes
in `OnPostgres` or `OnMongo`, so another backend is one more class here and one
more subclass per contract.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.admin import AdminAction, AdminAuditLog, IAdminAuditLogRepository
from app.domain.billing import (
    IInvoiceRepository,
    IPlanRepository,
    ISubscriptionRepository,
    IWebhookEventRepository,
    Plan,
    PlanInterval,
)
from app.domain.chat.repository import IConversationRepository
from app.domain.ingestion import Document
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import ITabularProfileRepository, ITabularStore
from app.domain.users.entities import User
from app.domain.users.repository import IUserRepository
from app.infrastructure.db.mongo import connection as mongo
from app.infrastructure.db.mongo.admin_audit_log_repository import MongoAdminAuditLogRepository
from app.infrastructure.db.mongo.conversation_repository import MongoConversationRepository
from app.infrastructure.db.mongo.document_repository import MongoDocumentRepository
from app.infrastructure.db.mongo.invoice_repository import MongoInvoiceRepository
from app.infrastructure.db.mongo.json_text import from_json_text
from app.infrastructure.db.mongo.plan_repository import MongoPlanRepository
from app.infrastructure.db.mongo.subscription_repository import MongoSubscriptionRepository
from app.infrastructure.db.mongo.tabular_profile_repository import MongoTabularProfileRepository
from app.infrastructure.db.mongo.tabular_store import MongoTabularStore
from app.infrastructure.db.mongo.user_repository import MongoUserRepository
from app.infrastructure.db.mongo.webhook_event_repository import MongoWebhookEventRepository
from app.infrastructure.db.postgres.admin_audit_log_repository import (
    PostgresAdminAuditLogRepository,
)
from app.infrastructure.db.postgres.conversation_repository import PostgresConversationRepository
from app.infrastructure.db.postgres.document_repository import PostgresDocumentRepository
from app.infrastructure.db.postgres.invoice_repository import PostgresInvoiceRepository
from app.infrastructure.db.postgres.models import (
    AdminAuditLogModel,
    InvoiceModel,
    MessageModel,
    TabularColumnProfileModel,
    TabularRowModel,
)
from app.infrastructure.db.postgres.plan_repository import PostgresPlanRepository
from app.infrastructure.db.postgres.subscription_repository import PostgresSubscriptionRepository
from app.infrastructure.db.postgres.tabular_profile_repository import (
    PostgresTabularProfileRepository,
)
from app.infrastructure.db.postgres.tabular_store import PostgresTabularStore
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.infrastructure.db.postgres.webhook_event_repository import (
    PostgresWebhookEventRepository,
)

ORG = "org-1"
OTHER_ORG = "org-2"


@dataclass(slots=True)
class Backend(ABC):
    """All repositories of one backend, and a look behind them.

    The counts read the database directly: a repository could hide records that
    it should have deleted.
    """

    users: IUserRepository
    documents: IDocumentRepository
    conversations: IConversationRepository
    profiles: ITabularProfileRepository
    rows: ITabularStore
    audit_log: IAdminAuditLogRepository
    plans: IPlanRepository
    subscriptions: ISubscriptionRepository
    invoices: IInvoiceRepository
    webhook_events: IWebhookEventRepository
    #: Raised for a second profile of a column. The interface doesn't name it.
    duplicate_column_error: type[Exception]

    @abstractmethod
    async def count_messages(self, conversation_id: UUID) -> int:
        """How many messages are stored for the conversation."""

    @abstractmethod
    async def count_profiles(self, document_id: UUID) -> int:
        """How many column profiles are stored for the document."""

    @abstractmethod
    async def count_rows(self, document_id: UUID) -> int:
        """How many rows are stored for the document, over all of its tables."""

    @abstractmethod
    async def count_invoices(self, subscription_id: UUID) -> int:
        """How many invoices are stored for the subscription."""

    @abstractmethod
    async def audit_entries(self) -> list[AdminAuditLog]:
        """The stored audit log, oldest first. The application only writes it."""

    async def create_user(self) -> UUID:
        user = User(email=f"user-{uuid4()}@example.com", hashed_password="hashed", name="User")
        return (await self.users.create(user)).id

    async def create_plan(self) -> UUID:
        plan = Plan(uuid4(), "Team", 1_999, "EUR", PlanInterval.MONTH, {"max_docs": 5})
        await self.plans.add_if_missing(plan)
        return plan.id

    async def create_document(self, org_id: str = ORG, **overrides: object) -> Document:
        values: dict[str, object] = {
            "filename": "sales.xlsx",
            "file_type": ".xlsx",
            "storage_uri": "file:///tmp/sales.xlsx",
            "uploaded_by": await self.create_user(),
            **overrides,
        }
        return await self.documents.create(
            Document(org_id=org_id, **values)  # type: ignore[arg-type]
        )


@dataclass(slots=True)
class PostgresBackend(Backend):
    sessionmaker: async_sessionmaker[AsyncSession]

    async def _count(self, model: type, column: object, value: UUID) -> int:
        async with self.sessionmaker() as session:
            statement = select(func.count()).select_from(model).where(column == value)
            return await session.scalar(statement) or 0

    async def count_messages(self, conversation_id: UUID) -> int:
        return await self._count(MessageModel, MessageModel.conversation_id, conversation_id)

    async def count_profiles(self, document_id: UUID) -> int:
        model = TabularColumnProfileModel
        return await self._count(model, model.document_id, document_id)

    async def count_rows(self, document_id: UUID) -> int:
        return await self._count(TabularRowModel, TabularRowModel.document_id, document_id)

    async def count_invoices(self, subscription_id: UUID) -> int:
        return await self._count(InvoiceModel, InvoiceModel.subscription_id, subscription_id)

    async def audit_entries(self) -> list[AdminAuditLog]:
        model = AdminAuditLogModel
        async with self.sessionmaker() as session:
            rows = await session.scalars(select(model).order_by(model.created_at))
            return [
                AdminAuditLog(
                    action=AdminAction(row.action),
                    target=row.target,
                    actor_id=row.actor_id,
                    actor_email=row.actor_email,
                    changes=row.changes,
                    id=row.id,
                    created_at=row.created_at,
                )
                for row in rows
            ]


@dataclass(slots=True)
class MongoBackend(Backend):
    connection: mongo.MongoConnection

    async def _count(self, collection: str, field: str, value: UUID) -> int:
        return await (await self.connection.collection(collection)).count_documents({field: value})

    async def count_messages(self, conversation_id: UUID) -> int:
        return await self._count(mongo.MESSAGES, "conversation_id", conversation_id)

    async def count_profiles(self, document_id: UUID) -> int:
        return await self._count(mongo.COLUMN_PROFILES, "document_id", document_id)

    async def count_rows(self, document_id: UUID) -> int:
        return await self._count(mongo.TABULAR_ROWS, "document_id", document_id)

    async def count_invoices(self, subscription_id: UUID) -> int:
        collection = await self.connection.collection(mongo.SUBSCRIPTIONS)
        record = await collection.find_one({"_id": subscription_id})
        return 0 if record is None else len(record["invoices"])

    async def audit_entries(self) -> list[AdminAuditLog]:
        collection = await self.connection.collection(mongo.ADMIN_AUDIT_LOGS)
        return [
            AdminAuditLog(
                action=AdminAction(record["action"]),
                target=record["target"],
                actor_id=record["actor_id"],
                actor_email=record["actor_email"],
                changes=from_json_text(record["changes"]),
                id=record["_id"],
                created_at=record["created_at"],
            )
            async for record in collection.find().sort("created_at")
        ]


def build_postgres_backend(sessionmaker: async_sessionmaker[AsyncSession]) -> PostgresBackend:
    return PostgresBackend(
        users=PostgresUserRepository(sessionmaker),
        documents=PostgresDocumentRepository(sessionmaker),
        conversations=PostgresConversationRepository(sessionmaker),
        profiles=PostgresTabularProfileRepository(sessionmaker),
        rows=PostgresTabularStore(sessionmaker),
        audit_log=PostgresAdminAuditLogRepository(sessionmaker),
        plans=PostgresPlanRepository(sessionmaker),
        subscriptions=PostgresSubscriptionRepository(sessionmaker),
        invoices=PostgresInvoiceRepository(sessionmaker),
        webhook_events=PostgresWebhookEventRepository(sessionmaker),
        duplicate_column_error=IntegrityError,
        sessionmaker=sessionmaker,
    )


def build_mongo_backend(connection: mongo.MongoConnection) -> MongoBackend:
    return MongoBackend(
        users=MongoUserRepository(connection),
        documents=MongoDocumentRepository(connection),
        conversations=MongoConversationRepository(connection),
        profiles=MongoTabularProfileRepository(connection),
        rows=MongoTabularStore(connection),
        audit_log=MongoAdminAuditLogRepository(connection),
        plans=MongoPlanRepository(connection),
        subscriptions=MongoSubscriptionRepository(connection),
        invoices=MongoInvoiceRepository(connection),
        webhook_events=MongoWebhookEventRepository(connection),
        duplicate_column_error=ValueError,
        connection=connection,
    )


class OnPostgres:
    """Runs a contract against a real Postgres."""

    @pytest.fixture
    def backend(self, postgres_sessionmaker: async_sessionmaker[AsyncSession]) -> Backend:
        return build_postgres_backend(postgres_sessionmaker)


class OnMongo:
    """Runs a contract against a real MongoDB."""

    @pytest.fixture
    def backend(self, mongo_connection: mongo.MongoConnection) -> Backend:
        return build_mongo_backend(mongo_connection)
