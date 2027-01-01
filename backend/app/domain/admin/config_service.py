"""`AdminConfigService` — reads and changes `system_config` for administrators (STORY-050)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

from app.core.config import ConfigService
from app.core.config_schema import SECTION_SCHEMAS, check_section, known_settings
from app.domain.admin.entities import AdminAction, AdminAuditLog, ConfigUpdate
from app.domain.admin.errors import ConfigNotSavedError, ConfigProblem, InvalidConfigError
from app.domain.admin.repository import IAdminAuditLogRepository
from app.domain.users.entities import User

logger = logging.getLogger(__name__)

Values = dict[str, Any]

#: Setting -> what its change doesn't do by itself.
_WARNINGS: dict[str, str] = {
    "db.active": (
        "No data was copied to the new database, and documents still waiting to be processed "
        "stay in the old one. Everyone needs an account there, "
        "administrators included: without an administrator's account in the new database, "
        "this API can't be used to switch back."
    ),
    "storage.active": (
        "No files were moved. Documents stored by the previous backend can't be processed or "
        "deleted until it is active again."
    ),
    "llm.active": "llm.model must be a model of the new provider.",
    "llm.embedding_active": "Documents must be embedded again: their vectors don't fit anymore.",
    "llm.embedding_model": "Documents must be embedded again: their vectors don't fit anymore.",
    "vectorstore.active": "No vectors were moved to the new vector store.",
}


class AdminConfigService:
    """Validates config writes, records them in the audit log, and applies them."""

    def __init__(
        self,
        config_service: ConfigService,
        audit_log_of: Callable[[str], Awaitable[IAdminAuditLogRepository]],
    ) -> None:
        """Create the service.

        Args:
            config_service: The only way `system_config` is read and written.
            audit_log_of: Returns the audit log in the given database backend.
        """
        self._config_service = config_service
        self._audit_log_of = audit_log_of

    async def read(self) -> dict[str, Values]:
        """Every section, complete: settings missing in Mongo have their env default.

        Settings the application doesn't know are left out, so that a credential
        somebody put into the collection by hand isn't shown.
        """
        # Another process may have changed something since it was cached.
        self._config_service.invalidate()
        config = {}
        for section in SECTION_SCHEMAS:
            stored = known_settings(section, await self._config_service.get(section))
            config[section] = _merge(self._config_service.default_section(section), stored)
        return config

    async def update(self, patch: Values, actor: User) -> ConfigUpdate:
        """Apply `patch`, a JSON merge patch (RFC 7396) of what `read` returns.

        Settings it doesn't mention keep their value, and `null` removes one. A
        section without any change is neither validated nor written.

        Raises:
            InvalidConfigError: if anything in `patch` is invalid. Nothing is saved.
            ConfigNotSavedError: if a section could not be audited or stored.
        """
        config = await self.read()
        updates: dict[str, tuple[Values, Values]] = {}
        problems: list[ConfigProblem] = []
        for section, values in patch.items():
            if section not in SECTION_SCHEMAS:
                known = ", ".join(SECTION_SCHEMAS)
                problems.append(ConfigProblem((section,), f"Unknown section. Known: {known}"))
            elif not isinstance(values, dict):
                problems.append(ConfigProblem((section,), "Must be an object"))
            else:
                new = _merge(config[section], values)
                if changes := _changes(config[section], new):
                    problems += check_section(section, new, config[section])
                    updates[section] = new, changes
        if problems:
            raise InvalidConfigError(problems)

        saved: list[str] = []
        # The database last, so that the other changes are audited where the actor is from.
        for section in sorted(updates, key=lambda name: name == "db"):
            new, changes = updates[section]
            databases = [config["db"]["active"]]
            if section == "db":
                databases.append(new["active"])
            try:
                await self._audit_and_save(section, new, changes, databases, actor)
            except Exception as exc:
                logger.exception("The config section %s could not be saved", section)
                raise ConfigNotSavedError(section, saved) from exc
            saved.append(section)
        return ConfigUpdate(
            config=await self.read(),
            warnings=list(
                dict.fromkeys(
                    warning
                    for section, (_, changes) in updates.items()
                    for path in changes
                    if (warning := _WARNINGS.get(f"{section}.{path}"))
                )
            ),
        )

    async def _audit_and_save(
        self, section: str, new: Values, changes: Values, databases: list[str], actor: User
    ) -> None:
        """Save a section, but only once its audit log entry is stored.

        A switch of the database is recorded in both. That also proves that the
        new one works: otherwise nobody could log in to switch back.
        """
        entry = AdminAuditLog(
            action=AdminAction.CONFIG_UPDATE,
            target=section,
            actor_id=actor.id,
            actor_email=actor.email,
            changes=changes,
        )
        recorded: list[IAdminAuditLogRepository] = []
        try:
            for database in databases:
                audit_log = await self._audit_log_of(database)
                await audit_log.add(entry)
                recorded.append(audit_log)
            await self._config_service.set(section, new)
        except Exception:
            # The write may have reached MongoDB even so; don't serve the old value for long.
            self._config_service.invalidate(section)
            failure = replace(entry, id=uuid4(), action=AdminAction.CONFIG_UPDATE_FAILED)
            for audit_log in recorded:
                try:
                    await audit_log.add(failure)
                except Exception:
                    logger.exception("The failed change of %s could not be audited", section)
            raise


def _merge(target: Values, patch: Values) -> Values:
    """Apply a JSON merge patch (RFC 7396) without changing the arguments."""
    merged = dict(target)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict):
            existing = merged.get(key)
            merged[key] = _merge(existing if isinstance(existing, dict) else {}, value)
        else:
            merged[key] = value
    return merged


def _flatten(values: Values, prefix: str = "") -> Values:
    flat: Values = {}
    for key, value in values.items():
        if isinstance(value, dict):
            flat |= _flatten(value, f"{prefix}{key}.")
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def _changes(old: Values, new: Values) -> dict[str, dict[str, Any]]:
    """Path -> old and new value, for each setting that differs. A missing one is `None`."""
    before, after = _flatten(old), _flatten(new)
    return {
        path: {"old": before.get(path), "new": after.get(path)}
        for path in before | after
        if before.get(path) != after.get(path)
    }
