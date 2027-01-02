"""The contract of `IRetriever`, over the same two organizations for every retriever."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID, uuid4

import pytest

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.processing import (
    AnswerMode,
    ChunkFilter,
    DocumentChunk,
    EmbeddingMatchColumnSelector,
)
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.row_lookup import RowLookupAnswerer
from app.domain.retrieval import (
    IRetriever,
    SemanticRetriever,
    TabularFirstRetriever,
    TabularRetriever,
)
from tests.contract.framework import Contract
from tests.fakes import (
    ConditionReadingLLM,
    InMemoryRepositories,
    InMemoryVectorStore,
    WordEmbeddingProvider,
)

ORG, OTHER_ORG, EMPTY_ORG = "org-1", "org-2", "org-3"
TABLE_QUESTION = "What is the total revenue?"
TEXT_QUESTION = "When is the office closed?"


@dataclass(frozen=True, slots=True)
class Library:
    """Each of two orgs has a spreadsheet and a text, which both fit the questions."""

    repositories: InMemoryRepositories
    vectors: InMemoryVectorStore
    #: The ids of an org's documents.
    documents: dict[str, set[UUID]]

    def semantic(self) -> SemanticRetriever:
        return SemanticRetriever(WordEmbeddingProvider(), self.vectors)

    def tabular(self) -> TabularRetriever:
        lookup = RowLookupAnswerer(
            self.repositories.store, FilterExtractor(ConditionReadingLLM())
        )
        return TabularRetriever(
            self.repositories.documents,
            self.repositories.profiles,
            EmbeddingMatchColumnSelector(WordEmbeddingProvider()),
            {AnswerMode.ANALYTICAL: lookup},
        )


async def _library() -> Library:
    library = Library(InMemoryRepositories(), InMemoryVectorStore(), {})
    for org_id in (ORG, OTHER_ORG):
        column = {"name": "Revenue", "dtype": "float", "sample_values": []}
        sheet = await library.repositories.documents.create(
            Document(
                org_id=org_id,
                filename="sales.csv",
                file_type=".csv",
                storage_uri="file:///sales.csv",
                uploaded_by=uuid4(),
                schema_json={"tables": [{"name": None, "columns": [column]}]},
                status=DocumentStatus.READY,
            )
        )
        rows = [{"Revenue": 10.5}, {"Revenue": 20.0}]
        await library.repositories.store.store_rows(sheet.id, org_id, None, rows)
        text_id = uuid4()
        texts = ["The office is closed on Sunday.", "The office is big.", "Lunch is at noon."]
        chunks = [
            DocumentChunk(text_id, org_id, index, text, "office.txt")
            for index, text in enumerate(texts)
        ]
        await library.vectors.upsert(
            chunks, await WordEmbeddingProvider().embed_documents(texts)
        )
        library.documents[org_id] = {sheet.id, text_id}
    return library


class RetrieverContract(Contract, ABC):
    interface = IRetriever
    #: Questions it finds something for.
    questions: ClassVar[list[str]]

    @abstractmethod
    def build(self, library: Library) -> IRetriever: ...

    @pytest.fixture
    async def library(self) -> Library:
        return await _library()

    @pytest.fixture
    def subject(self, library: Library) -> IRetriever:
        return self.build(library)

    @pytest.mark.parametrize("top_k", [1, 2, 10])
    async def test_finds_up_to_top_k_chunks_the_most_relevant_first(
        self, subject: IRetriever, top_k: int
    ) -> None:
        for question in self.questions:
            found = await subject.retrieve(question, top_k, ChunkFilter(ORG, kind=None))

            assert 1 <= len(found) <= top_k
            scores = [chunk.score for chunk in found]
            assert scores == sorted(scores, reverse=True)
            assert all(chunk.content and chunk.source for chunk in found)

    async def test_finds_only_documents_of_the_org(
        self, subject: IRetriever, library: Library
    ) -> None:
        for question in self.questions:
            for org_id in (ORG, OTHER_ORG):
                found = await subject.retrieve(question, 10, ChunkFilter(org_id, kind=None))
                assert found
                assert {chunk.document_id for chunk in found} <= library.documents[org_id]

            assert await subject.retrieve(question, 10, ChunkFilter(EMPTY_ORG, kind=None)) == []
            for document_id in library.documents[OTHER_ORG]:
                filters = ChunkFilter(ORG, doc_id=document_id, kind=None)
                assert await subject.retrieve(question, 10, filters) == []

    async def test_obeys_the_filters(self, subject: IRetriever) -> None:
        for question in self.questions:
            (best, *_) = await subject.retrieve(question, 10, ChunkFilter(ORG, kind=None))

            for filters in (
                ChunkFilter(ORG, doc_id=best.document_id, kind=None),
                ChunkFilter(ORG, source=best.source, kind=None),
            ):
                found = await subject.retrieve(question, 10, filters)
                assert best in found
                assert {chunk.document_id for chunk in found} == {best.document_id}
            filters = ChunkFilter(ORG, source="other.txt", kind=None)
            assert await subject.retrieve(question, 10, filters) == []

    @pytest.mark.parametrize(
        ("query", "top_k"), [("", 5), (" \n", 5), (TABLE_QUESTION, 0), (TEXT_QUESTION, -1)]
    )
    async def test_input_that_makes_no_sense_is_refused(
        self, subject: IRetriever, query: str, top_k: int
    ) -> None:
        with pytest.raises(ValueError):
            await subject.retrieve(query, top_k, ChunkFilter(ORG))


class TestSemanticRetriever(RetrieverContract):
    implementation = SemanticRetriever
    questions = [TEXT_QUESTION]

    def build(self, library: Library) -> IRetriever:
        return library.semantic()


class TestTabularRetriever(RetrieverContract):
    implementation = TabularRetriever
    questions = [TABLE_QUESTION]

    def build(self, library: Library) -> IRetriever:
        return library.tabular()


class TestTabularFirstRetriever(RetrieverContract):
    implementation = TabularFirstRetriever
    questions = [TABLE_QUESTION, TEXT_QUESTION]

    def build(self, library: Library) -> IRetriever:
        return TabularFirstRetriever(library.tabular(), library.semantic())
