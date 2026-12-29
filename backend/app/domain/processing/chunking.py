"""Chunk value object + chunk size/overlap settings (STORY-015, plan §4.2).

Pure domain types: parsing `system_config.ingestion.chunking` happens here,
but *resolving* that section (Mongo -> env -> default) stays with
`ConfigService`, called by whoever builds the pipeline.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid5

from app.domain.processing.errors import InvalidChunkingConfigError


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    """One embeddable piece of a document (plan §6 "DocumentChunk").

    `page` is 1-indexed and only set for paginated sources (PDF). `org_id`
    travels with every chunk so later consumers can scope by tenant.
    """

    document_id: UUID
    org_id: str
    index: int
    content: str
    source: str
    page: int | None = None

    @property
    def id(self) -> UUID:
        """Deterministic id: reprocessing a document yields the same chunk ids.

        Tasks can be redelivered (`task_acks_late`), so whatever stores
        chunks must be able to overwrite rather than duplicate them.
        """
        return uuid5(self.document_id, str(self.index))


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    """Chunk size and overlap, both in characters."""

    chunk_size: int
    chunk_overlap: int

    def __post_init__(self) -> None:
        if self.chunk_size < 1 or not 0 <= self.chunk_overlap < self.chunk_size:
            raise InvalidChunkingConfigError(
                "Chunking needs chunk_size >= 1 and 0 <= chunk_overlap < chunk_size, got "
                f"chunk_size={self.chunk_size}, chunk_overlap={self.chunk_overlap}"
            )


@dataclass(frozen=True, slots=True)
class ChunkingSettings:
    """The default `ChunkingConfig` plus per-file-type overrides."""

    default: ChunkingConfig
    by_file_type: Mapping[str, ChunkingConfig] = field(default_factory=dict)

    @classmethod
    def from_section(cls, section: Mapping[str, Any]) -> ChunkingSettings:
        """Parse a complete `ingestion.chunking` mapping.

        A per-type override may set just one value; the other is inherited.

        Raises:
            InvalidChunkingConfigError: if any size/overlap pair is invalid.
        """

        def _parse(values: Mapping[str, Any]) -> ChunkingConfig:
            return ChunkingConfig(
                chunk_size=int(values["chunk_size"]),
                chunk_overlap=int(values["chunk_overlap"]),
            )

        return cls(
            default=_parse(section),
            by_file_type={
                _normalize(file_type): _parse({**section, **override})
                for file_type, override in (section.get("by_file_type") or {}).items()
            },
        )

    def for_file_type(self, file_type: str) -> ChunkingConfig:
        """Return the config for `file_type` (`".pdf"` or `"pdf"`, any case)."""
        return self.by_file_type.get(_normalize(file_type), self.default)


def _normalize(file_type: str) -> str:
    return file_type.lower().lstrip(".")
