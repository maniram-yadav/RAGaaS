"""FastAPI application entrypoint for the RAGaaS backend.

This module wires the ASGI `app` instance consumed by `uvicorn app.main:app`.
Business routers are mounted here story-by-story (see `app/api/`).
"""

from fastapi import FastAPI

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.billing import router as billing_router
from app.api.chat import router as chat_router
from app.api.documents import router as documents_router
from app.api.plans import router as plans_router

app = FastAPI(title="RAGaaS API")
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(plans_router)
app.include_router(billing_router)


@app.get("/health")
async def health() -> dict[str, str]:
    """Trivial liveness probe.

    Returns:
        A static payload confirming the ASGI process is up and serving
        requests. Real readiness checks (Postgres/Mongo/Redis/Qdrant
        connectivity) are added by the stories that introduce those
        dependencies.
    """
    return {"status": "ok"}
