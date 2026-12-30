"""`VectorStoreFactory` — resolves the active `IVectorStore`.

Same registry pattern as `app.core.embedding_provider_factory`. A new vector
store is one new module that calls `register_vector_store("<name>")` on its
builder, plus one new entry in `_VECTOR_STORE_MODULES`.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

from app.core.config import ConfigService, get_config_service
from app.domain.processing.vector_store import IVectorStore

VectorStoreBuilder = Callable[[dict[str, Any]], IVectorStore]

#: store name (matches `system_config.vectorstore.active`) -> builder taking
#: the resolved `vectorstore` section.
VECTOR_STORE_REGISTRY: dict[str, VectorStoreBuilder] = {}


def register_vector_store(store: str) -> Callable[[VectorStoreBuilder], VectorStoreBuilder]:
    """Decorator registering a builder as the factory for `store`."""

    def _decorator(builder: VectorStoreBuilder) -> VectorStoreBuilder:
        VECTOR_STORE_REGISTRY[store] = builder
        return builder

    return _decorator


#: Modules that self-register a builder when imported.
_VECTOR_STORE_MODULES: tuple[str, ...] = ("app.infrastructure.vectorstore.qdrant",)


def _ensure_registered() -> None:
    for module_name in _VECTOR_STORE_MODULES:
        import_module(module_name)


class VectorStoreFactory:
    """Resolves the currently-active `IVectorStore`."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get(self) -> IVectorStore:
        """Return the store for `system_config.vectorstore.active`.

        Raises:
            ValueError: if no vector store is registered under that name.
        """
        # A Mongo section replaces the defaults wholesale, so fill back in any
        # key a stored `vectorstore` section omits.
        section = {
            **self._config_service.default_section("vectorstore"),
            **await self._config_service.get("vectorstore"),
        }
        active = section["active"]
        try:
            builder = VECTOR_STORE_REGISTRY[active]
        except KeyError as exc:
            known = sorted(VECTOR_STORE_REGISTRY)
            raise ValueError(
                f"No vector store registered for {active!r}. Known vector stores: {known}"
            ) from exc
        return builder(section)


@lru_cache
def get_vector_store_factory() -> VectorStoreFactory:
    """Return the process-wide cached `VectorStoreFactory` (Singleton-via-DI)."""
    return VectorStoreFactory()
