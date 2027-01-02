"""SQLAlchemy 2.0 async ORM models for the Postgres backend.

`UserModel` is the persistence-layer mapping for `app.domain.users.entities.User`.
`DocumentModel` is the persistence-layer mapping for
`app.domain.ingestion.entities.Document` (STORY-009). `ConversationModel` and
`MessageModel` map `app.domain.chat.entities` (STORY-022), and
`TabularColumnProfileModel` maps `app.domain.processing.column_profile`
(STORY-027). `TabularRowModel` holds the rows of `ITabularStore` (STORY-029),
`AdminAuditLogModel` maps `app.domain.admin.entities` (STORY-050), `PlanModel` maps
`app.domain.billing.entities` (STORY-052), `SubscriptionModel` and `InvoiceModel` map
`app.domain.billing.subscriptions` (STORY-054), and `WebhookEventModel` holds what
`IWebhookEventRepository` remembers (STORY-055). All intentionally live here
(infra), not in `app/domain/**` — the domain layer stays framework-free
(Dependency Inversion). Conversion between an ORM row and its domain entity
happens in the matching `Postgres*Repository`.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.postgres.base import Base


class UserModel(Base):
    """`users` table — mirrors the plan's `User(id, email, hashed_password,
    name, role, org_id, created_at)` entity, plus `updated_at`.
    """

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Plain string placeholder for now; STORY-006 introduces the `Role` enum.
    role: Mapped[str] = mapped_column(String(32), nullable=False, server_default="member")
    # Placeholder for the not-yet-built org/tenant model (STORY-006 notes).
    org_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DocumentModel(Base):
    """`documents` table — mirrors the plan's `Document(id, org_id, filename,
    file_type, storage_uri, schema_json[nullable], status, uploaded_by,
    created_at)` entity (plan §6).
    """

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Not a foreign key: the org/tenant model doesn't exist yet (mirrors
    # `UserModel.org_id`'s placeholder), but every query filters by it.
    org_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    # Populated by the Excel/Csv loaders (STORY-026); every other loader
    # leaves this `NULL`.
    schema_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="uploaded")
    # Why processing failed; `NULL` unless `status` is "failed".
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ConversationModel(Base):
    """`conversations` table — mirrors the plan's `Conversation` entity (§6)."""

    __tablename__ = "conversations"
    # Serves `list_conversations`: filter by org and user, sort by activity.
    __table_args__ = (
        Index("ix_conversations_org_id_user_id_updated_at", "org_id", "user_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Not a foreign key yet, like `DocumentModel.org_id`.
    org_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MessageModel(Base):
    """`messages` table — mirrors the plan's `Message` entity (§6)."""

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # `none_as_null`: without it, `None` is stored as the JSON value `null`,
    # which `IS NULL` doesn't match.
    sources_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    masked_entities_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    tokens_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TabularColumnProfileModel(Base):
    """`tabular_column_profiles` table — the plan's `TabularColumnProfile` entity (§6)."""

    __tablename__ = "tabular_column_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    # Keeps the columns in the order of the file; not part of the entity.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    table_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    column_name: Mapped[str] = mapped_column(Text, nullable=False)
    dtype: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    sample_values: Mapped[list[Any]] = mapped_column(JSON, nullable=False)

    # Also serves lookups by document. The column name is hashed, because an
    # index entry is limited to about 2,700 bytes and a name may be longer.
    __table_args__ = (
        Index(
            "uq_tabular_column_profiles_document_id_table_name_column_name",
            "document_id",
            "table_name",
            func.md5(column_name),
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )


class TabularRowModel(Base):
    """`tabular_rows` table — every row of every spreadsheet, one JSON object each."""

    __tablename__ = "tabular_rows"

    document_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    # The sheet of a workbook; `NULL` for a CSV file.
    table_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The row's position in the file, from 0.
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    # Column name -> value.
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    # The unique index is the key: a primary key can't contain a nullable
    # column, and a surrogate one would cost a second index on a large table.
    __mapper_args__ = {"primary_key": [document_id, table_name, row_index]}
    __table_args__ = (
        Index(
            "uq_tabular_rows_document_id_table_name_row_index",
            "document_id",
            "table_name",
            "row_index",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )


class AdminAuditLogModel(Base):
    """`admin_audit_logs` table — what administrators changed, and when (plan §11)."""

    __tablename__ = "admin_audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    # Not a foreign key: an entry outlives the account, and after a switch of the
    # database the account is in the other one.
    actor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    actor_email: Mapped[str] = mapped_column(String(320), nullable=False)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )


class PlanModel(Base):
    """`plans` table — what customers can subscribe to (plan §6)."""

    __tablename__ = "plans"

    # No default: a plan has the same id in every database.
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    interval: Mapped[str] = mapped_column(String(16), nullable=False)
    quotas_json: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)


class SubscriptionModel(Base):
    """`subscriptions` table — plans sold to organizations (plan §6)."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        Index(
            "uq_subscriptions_provider_provider_subscription_id",
            "provider",
            "provider_subscription_id",
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Not a foreign key yet, like `DocumentModel.org_id`.
    org_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plans.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_subscription_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InvoiceModel(Base):
    """`invoices` table — invoices for subscriptions (plan §6)."""

    __tablename__ = "invoices"
    # Also serves lookups by subscription. Not unique by the provider's id alone:
    # two providers could use the same one.
    __table_args__ = (
        Index(
            "uq_invoices_subscription_id_provider_invoice_id",
            "subscription_id",
            "provider_invoice_id",
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False
    )
    provider_invoice_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # 32 bits aren't enough for currencies with small units.
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WebhookEventModel(Base):
    """`webhook_events` table — events of payment providers that were processed."""

    __tablename__ = "webhook_events"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    # Not read by the application. It allows deleting old records.
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
