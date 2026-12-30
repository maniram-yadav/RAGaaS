"""`TabularRetriever` — answers from spreadsheets behind `IRetriever` (plan §4.3, STORY-033)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePath
from uuid import uuid5

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import (
    MIN_CONFIDENCE,
    AnswerMode,
    ChunkFilter,
    ChunkKind,
    ColumnSelection,
    ColumnSelectionError,
    ColumnSelectionStrategy,
    EmbeddingProviderError,
    ITabularProfileRepository,
    TabularAnswer,
    TabularAnswerer,
    TabularAnswerError,
    TabularColumnProfile,
    UnresolvedPart,
    VectorStoreError,
    load_column_profiles,
)
from app.domain.processing.tabular_text import remarks, result_table, statement
from app.domain.retrieval.retriever import IRetriever, RetrievedChunk

logger = logging.getLogger(__name__)

#: Rows beyond this are left out of `content`, but not of `TableResult.answer`.
_MAX_CONTENT_LENGTH = 20_000


@dataclass(frozen=True, slots=True)
class TableResult(RetrievedChunk):
    """What a spreadsheet says about a question, as a chunk.

    `content` is the result as text, for consumers that only know chunks.
    `chunk_id` identifies the table; no chunk is stored under it. `score` is the
    confidence that this is the table the question is about.

    If `answer.is_answered` is false, `content` only says why there is no result.
    """

    answer: TabularAnswer


@dataclass(frozen=True, slots=True)
class _Table:
    """A table of one of the org's spreadsheets, and its columns under its real name."""

    document: Document
    name: str | None
    profiles: tuple[TabularColumnProfile, ...]


class TabularRetriever(IRetriever):
    """Computes or finds the answer in the one spreadsheet table a question is about.

    It returns a single `TableResult`, or nothing if the question isn't about a
    spreadsheet. If it may be, but that isn't certain, or the question can't be
    answered from the table, the result has no value but the reason.

    `selector` sees the tables of all spreadsheets together, so that one that fits
    two files equally well is recognized as uncertain, and so that a question
    costs one selection however many files there are.
    """

    def __init__(
        self,
        document_repository: IDocumentRepository,
        profile_repository: ITabularProfileRepository,
        selector: ColumnSelectionStrategy,
        answerers: Mapping[AnswerMode, TabularAnswerer],
    ) -> None:
        self._document_repository = document_repository
        self._profile_repository = profile_repository
        self._selector = selector
        self._answerers = answerers

    async def retrieve(self, query: str, top_k: int, filters: ChunkFilter) -> list[RetrievedChunk]:
        if not query.strip():
            raise ValueError("query must not be blank")
        if top_k < 1:
            raise ValueError(f"top_k must be at least 1, got {top_k}")

        tables = await self._load_tables(filters)
        if not tables:
            return []
        try:
            picked = await self._selector.select(
                query,
                [
                    replace(profile, table_name=label)
                    for label, table in tables.items()
                    for profile in table.profiles
                ],
            )
        except ColumnSelectionError as exc:
            # The selector may not even have been asked about a spreadsheet question.
            logger.warning("Answering without spreadsheets: %s", exc)
            return []
        if picked is None or picked.table_name is None:
            return []
        table = tables[picked.table_name]
        selection = replace(
            picked, table_name=table.name, file_name=table.document.filename
        )
        answer = await self._answer(query, table, selection)
        return [_to_result(table, answer, selection.confidence)]

    async def _load_tables(self, filters: ChunkFilter) -> dict[str, _Table]:
        """Return the tables matching `filters` by a label that is unique among them."""
        if (
            filters.kind is ChunkKind.TEXT
            or filters.chunk_id is not None
            or filters.page is not None
        ):
            return {}
        documents = await self._document_repository.list_by_org(filters.org_id)
        tables: dict[str, _Table] = {}
        for document in sorted(documents, key=lambda d: d.created_at, reverse=True):
            if (
                document.schema_json is None
                or document.status is not DocumentStatus.READY
                or filters.doc_id not in (None, document.id)
                or filters.source not in (None, document.filename)
            ):
                continue
            by_name: dict[str | None, list[TabularColumnProfile]] = {}
            for profile in await load_column_profiles(document, self._profile_repository):
                if filters.table_name in (None, profile.table_name):
                    by_name.setdefault(profile.table_name, []).append(profile)
            for name, profiles in by_name.items():
                label = _unique(_label(document, name), tables)
                tables[label] = _Table(document, name, tuple(profiles))
        return tables

    async def _answer(
        self, question: str, table: _Table, selection: ColumnSelection
    ) -> TabularAnswer:
        def _unanswered(reason: str) -> TabularAnswer:
            return TabularAnswer(
                selection.table_name, selection.columns, unresolved=(UnresolvedPart(None, reason),)
            )

        if selection.confidence < MIN_CONFIDENCE:
            guess = ", ".join(selection.columns)
            return _unanswered(
                "It is unclear which table and columns the question means"
                + (f"; the closest match is {guess}" if guess else "")
                + ". Please name the file, the sheet and the columns."
            )
        try:
            return await self._answerers[selection.mode].answer(
                question, table.document.id, table.document.org_id, selection, table.profiles
            )
        except TabularAnswerError as exc:
            if isinstance(exc.__cause__, EmbeddingProviderError | VectorStoreError):
                raise exc.__cause__ from exc
            # `IRetriever` has no error for a failing LLM.
            logger.warning("Document %s: no tabular answer: %s", table.document.id, exc)
            return _unanswered("The question could not be analysed. Please try again.")


class TabularFirstRetriever(IRetriever):
    """Uses spreadsheets for the questions they answer, and `passages` for all others.

    A result from a spreadsheet is returned alone: passages next to it would let a
    model mix computed numbers with others. If the spreadsheet gives no result,
    the `TableResult` with the reason follows the passages.
    """

    def __init__(self, tabular: TabularRetriever, passages: IRetriever) -> None:
        self._tabular = tabular
        self._passages = passages

    async def retrieve(self, query: str, top_k: int, filters: ChunkFilter) -> list[RetrievedChunk]:
        tables: Sequence[RetrievedChunk] = await self._tabular.retrieve(
            query, top_k, replace(filters, kind=ChunkKind.TABLE_ROW)
        )
        if any(isinstance(table, TableResult) and table.answer.is_answered for table in tables):
            return list(tables)
        passages = await self._passages.retrieve(query, top_k, filters)
        # A passage is worth more than the reason if there is only room for one.
        return [*passages[: max(1, top_k - len(tables))], *tables][:top_k]


def _label(document: Document, table_name: str | None) -> str:
    stem = PurePath(document.filename).stem
    return stem if table_name is None else f"{stem}: {table_name}"


def _unique(label: str, taken: Mapping[str, object]) -> str:
    candidate, number = label, 1
    while candidate in taken:
        number += 1
        candidate = f"{label} ({number})"
    return candidate


def _to_result(table: _Table, answer: TabularAnswer, confidence: float) -> TableResult:
    return TableResult(
        chunk_id=uuid5(table.document.id, f"table:{table.name or ''}"),
        document_id=table.document.id,
        content=_content(answer),
        source=table.document.filename,
        page=None,
        score=confidence,
        answer=answer,
    )


def _content(answer: TabularAnswer) -> str:
    lines = [] if answer.table_name is None else [f"Sheet: {_json(answer.table_name)}"]
    if not answer.is_answered:
        return "\n".join(
            [
                *lines,
                "No result:",
                *(
                    part.reason if part.text is None else f"{_json(part.text)}: {part.reason}"
                    for part in answer.unresolved
                ),
            ]
        )
    lines += [statement(answer), *remarks(answer)]
    header, rows = result_table(answer)
    length = 0
    for number, row in enumerate(rows):
        line = _json(dict(zip(header, row, strict=True)))
        length += len(line)
        if number and length > _MAX_CONTENT_LENGTH:
            lines.append(f"(The other {len(rows) - number} rows are not listed here.)")
            break
        lines.append(line)
    return "\n".join(lines)


def _json(value: object) -> str:
    """`value` on a single line, so that it can't imitate the prompt's layout."""
    return json.dumps(value, ensure_ascii=False)
