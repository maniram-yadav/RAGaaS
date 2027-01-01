"""`/api/admin/config` router (STORY-050): `system_config` for administrators.

`system_config` applies to every organization of this deployment, so the only
role allowed here is `Role.ADMIN`, not the `OWNER` of an organization.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.deps import require_role
from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.domain.admin.config_service import AdminConfigService
from app.domain.admin.errors import ConfigNotSavedError, InvalidConfigError
from app.domain.users.entities import Role, User

router = APIRouter(prefix="/api/admin", tags=["admin"])

_require_admin = require_role(Role.ADMIN)


class ConfigUpdateResponse(BaseModel):
    """Response body for `PUT /api/admin/config`."""

    #: The same as `GET` returns.
    config: dict[str, dict[str, Any]]
    #: What the administrator still has to do, e.g. because no data was moved.
    warnings: list[str]


def get_admin_config_service(
    config_service: ConfigService = Depends(get_config_service),
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> AdminConfigService:
    """Build the `AdminConfigService` with the audit logs of the repository factory."""
    return AdminConfigService(config_service, repository_factory.get_admin_audit_log_repository)


@router.get("/config", dependencies=[Depends(_require_admin)])
async def get_config(
    admin_config: AdminConfigService = Depends(get_admin_config_service),
) -> dict[str, dict[str, Any]]:
    """Return every section of `system_config`, completed with the defaults of this server.

    Credentials are never part of it: they are only read from the environment.
    """
    return await admin_config.read()


@router.put("/config")
async def update_config(
    changes: dict[str, Any] = Body(
        examples=[{"storage": {"active": "s3", "s3": {"bucket": "files", "region": "eu-west-1"}}}]
    ),
    admin: User = Depends(_require_admin),
    admin_config: AdminConfigService = Depends(get_admin_config_service),
) -> ConfigUpdateResponse:
    """Change `system_config`, without a restart.

    Send only the settings to change, grouped as in `GET`: the others keep their
    value, and `null` removes an optional one. If anything is invalid, nothing is
    saved and the 422 names each problem. Every changed section is audited.

    Switching a database, storage or vector store moves no data. After a switch of
    `db.active` everyone needs an account in the new database, this administrator
    included.
    """
    try:
        update = await admin_config.update(changes, admin)
    except InvalidConfigError as exc:
        # The format of FastAPI's own validation errors.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=[
                {"type": "value_error", "loc": ["body", *problem.path], "msg": problem.message}
                for problem in exc.problems
            ],
        ) from exc
    except ConfigNotSavedError as exc:
        saved = f" Already saved: {', '.join(exc.saved)}." if exc.saved else ""
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"The section '{exc.section}' could not be saved or audited.{saved} "
            "If it selects another database, check that this one is running and migrated.",
        ) from exc
    return ConfigUpdateResponse(config=update.config, warnings=update.warnings)
