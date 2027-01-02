"""What the routers share to enforce plan quotas (STORY-056)."""

from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.domain.billing import (
    QUOTA_EXCEEDED,
    QuotaCheckError,
    QuotaExceededError,
    QuotaService,
)
from app.infrastructure.auth.redis_token_blacklist import get_redis_client
from app.infrastructure.quota.redis_quota import RedisTokenUsage, RedisUploadLock

logger = logging.getLogger(__name__)


class QuotaExceededResponse(BaseModel):
    """Body of a 402. `detail` tells the user what to do, and `code` is `quota_exceeded`."""

    detail: str
    code: str = QUOTA_EXCEEDED


async def get_quota_service(
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> QuotaService:
    """Build the `QuotaService` with the active database and the shared Redis client."""
    redis_client = get_redis_client()
    return QuotaService(
        plans=await repository_factory.get_plan_repository(),
        subscriptions=await repository_factory.get_subscription_repository(),
        documents=await repository_factory.get_document_repository(),
        conversations=await repository_factory.get_conversation_repository(),
        token_usage=RedisTokenUsage(redis_client),
        upload_lock=RedisUploadLock(redis_client),
    )


def quota_exceeded(exc: QuotaExceededError) -> JSONResponse:
    """The response to a request that a quota doesn't allow."""
    body = QuotaExceededResponse(detail=str(exc))
    return JSONResponse(body.model_dump(), status.HTTP_402_PAYMENT_REQUIRED)


def quota_check_failed(exc: QuotaCheckError) -> HTTPException:
    """The response if a quota can't be checked. Nothing is let through then."""
    logger.error("A quota could not be checked: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Your plan's limits could not be checked. Please try again.",
    )
