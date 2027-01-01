"""Domain entities of the admin config API (plan §7, §11)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4


class AdminAction(str, Enum):
    """What an audit log entry says the administrator did."""

    CONFIG_UPDATE = "config.update"
    #: Follows a `CONFIG_UPDATE` that ended in an error and was probably not applied.
    CONFIG_UPDATE_FAILED = "config.update_failed"


@dataclass(frozen=True, slots=True)
class AdminAuditLog:
    """Who changed what, and when. Never updated or deleted by the application."""

    action: AdminAction
    #: What was changed: the section of `system_config`.
    target: str
    actor_id: UUID
    #: Kept beside the id, because the account may be deleted later or belong to
    #: another database than the entry.
    actor_email: str
    #: Path of the setting, e.g. `s3.bucket` -> `{"old": ..., "new": ...}`.
    changes: dict[str, dict[str, Any]]
    id: UUID = field(default_factory=uuid4)
    #: Replaced by the time of the database server when the entry is stored.
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class ConfigUpdate:
    """The outcome of a successful config write."""

    #: Every section, as it is now.
    config: dict[str, dict[str, Any]]
    #: Consequences that the administrator has to deal with.
    warnings: list[str]
