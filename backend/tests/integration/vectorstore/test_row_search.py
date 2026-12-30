"""`RowIndexer` and `SerializedRowRetriever` over a live Qdrant (STORY-032)."""

from __future__ import annotations

from uuid import uuid4

from app.domain.ingestion import Document
from app.domain.processing import (
    AnswerMode,
    ChunkFilter,
    ColumnSelection,
    RowIndexer,
    SerializedRowRetriever,
    TabularColumnProfile,
)
from app.domain.retrieval import SemanticRetriever
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore
from tests.fakes import InMemoryDocumentRepository, InMemoryTabularStore, WordEmbeddingProvider

QUESTION = "Which rows mention late delivery?"


async def test_a_descriptive_question_finds_the_relevant_rows(store: QdrantVectorStore) -> None:
    """The acceptance criterion, among enough rows to need several batches."""
    notes = [f"Everything was fine with parcel {n}" for n in range(600)]
    notes[17] = "Customer complained about late delivery"
    notes[580] = "Late delivery, two weeks"
    rows = [{"order": n, "note": note} for n, note in enumerate(notes)]
    documents = InMemoryDocumentRepository()
    document = await documents.create(
        Document(
            org_id="org-1",
            filename="orders.csv",
            file_type=".csv",
            storage_uri="file:///orders.csv",
            uploaded_by=uuid4(),
            schema_json={"tables": [{"name": None, "row_count": len(rows)}]},
        )
    )
    tabular_store = InMemoryTabularStore(documents)
    await tabular_store.store_rows(document.id, "org-1", None, rows)
    embedder = WordEmbeddingProvider()
    await RowIndexer(documents, tabular_store, embedder, store).index(document)

    answer = await SerializedRowRetriever(tabular_store, embedder, store, max_rows=2).answer(
        QUESTION,
        document.id,
        "org-1",
        ColumnSelection(None, ("note",), AnswerMode.DESCRIPTIVE, None, 0.9),
        [TabularColumnProfile(document.id, None, c, "string", "", []) for c in ("order", "note")],
    )

    assert {row["order"] for row in answer.rows} == {17, 580}
    # Chat searches passages only.
    chat = SemanticRetriever(embedder, store)
    assert await chat.retrieve(QUESTION, 5, ChunkFilter(org_id="org-1")) == []
