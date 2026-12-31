# Tabular answer modes

## Overview

Answers a question from the table and columns that [column selection](tabular-column-selection.md) chose. Implements the
two answer modes of plan §4.2:

- **Row lookup** for analytical questions: filter, sum, average, count or list the rows of the
  [tabular store](tabular-store.md). An LLM only reads the conditions ("in March") out of the question. They are checked
  in code, and the value is computed without the LLM.
- **[Row search](#row-search)** for descriptive questions ("which rows mention late delivery?"): find the rows closest in
  meaning, using embeddings.

[In chat](#in-chat), `TabularRetriever` picks the spreadsheet and the mode, and the
[generation chain](generation-chain.md#answers-from-spreadsheets) shows the result as a Markdown table with a short
narrative (plan §4.3/§4.4).

## Interfaces / contracts

In `app.domain.processing`:

- `TabularAnswerer.answer(question, document_id, org_id, selection, profiles)` — the interface of both modes. Raises
  `TabularAnswerError` if the question can't be worked on, e.g. in an LLM outage, and `ValueError` if the selection is
  for the other mode or doesn't fit the profiles.
- `TabularAnswer` — `table_name`, `columns`, `filters`, `row_count`, and either `aggregation` with `value`, or `rows`.
  - **Check `is_answered` first.** If anything is in `unresolved`, there is no value, no rows and no `row_count`.
  - `rows` holds at most 100 rows (`MAX_RESULT_ROWS`) with only the selected columns; `row_count` is the full number.
    For row search see `scores` below.
  - `value` is `None` for a sum or average if no matching row has a number.
  - `skipped_cells` counts cells left out of a sum or average because they aren't numbers, such as "N/A".
  - `scores` is only set by row search. The rows are then the closest ones, best first, **not proven matches**, and
    `row_count` is just their number. Don't present either as exact.
  - `source_columns` names the columns the result comes from, see [Source columns](#source-columns). An answerer must set
    it itself: left out, it reads as "whole rows were counted".
- `UnresolvedPart(text, reason)` — a part of the question that couldn't be used, with a reason that can be shown to the user.
- `SerializedRowRetriever(store, embedding_provider, vector_store, max_rows=20)` — the row search.
- `RowIndexer(document_repository, tabular_store, embedding_provider, vector_store).index(document)` — makes the rows
  searchable.

Import the row lookup from its own modules, because re-exporting them would be an import cycle:

```python
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.row_lookup import RowLookupAnswerer

RowLookupAnswerer(store, FilterExtractor(llm))
```

- `app.domain.retrieval.TabularRetriever(document_repository, profile_repository, selector, answerers)` — an
  [`IRetriever`](retrieval.md); `answerers` maps each `AnswerMode` to a `TabularAnswerer`.
- `app.domain.retrieval.TableResult` — the `RetrievedChunk` it returns, with the `TabularAnswer` as `answer`.
- `app.domain.retrieval.TabularFirstRetriever(tabular, passages)` — spreadsheets first, other documents otherwise.

## In chat

1. Every question is compared with the columns of all `ready` spreadsheets of the org at once, by one
   [column selection](tabular-column-selection.md). An org without spreadsheets only pays for one database query.
2. If a table is chosen with at least `MIN_CONFIDENCE`, the answerer for its mode is asked. **Its result is then the only
   source**; text documents aren't searched.
3. Otherwise text documents are searched as before. If a spreadsheet may have been meant, but the pick was uncertain or the
   question unsupported, the answer also says so and why. With no text documents, that is the whole answer, and the LLM
   isn't asked for one.

- **Naming the file** ("in sales_2024") picks its table, and the whole name isn't taken for a condition. Tables that fit
  equally well make the pick uncertain. So does the same file uploaded twice: delete one of them.
- `retrieve` returns at most one `TableResult`. It returns nothing for `ChunkFilter.kind` `TEXT`, the default, because
  tables aren't passages; `doc_id`, `source` and `table_name` limit which tables are considered.
- `chunk_id` identifies the table. Nothing is stored under it.
- **Failures:** an embedding or vector store outage reaches the caller. If the LLM can't read the conditions, the result is
  unresolved with "Please try again", since `IRetriever` has no error for that. If the selection itself fails, only text
  documents are used and a warning is logged.

### Source columns

`TabularAnswer.source_columns` becomes `table.columns` in the
[chat response](chat-endpoint.md#sources-from-spreadsheets). It is in the order of the table, and differs from `columns`,
which are the columns the result was made with or shows:

| Result | `source_columns` |
|---|---|
| Sum, average, count of a column | that column |
| Count of rows | empty |
| Listed rows | the selected columns, without those only used as a condition |
| Row search | the selected columns, although whole rows are shown |

- The selection doesn't say which columns are only conditions. For listed rows, a column with a condition counts as asked for
  if the question names it outside of the words quoted for its conditions: "list the **region** and revenue of orders in
  North". Asking without the name ("*when* were the orders after March placed?") isn't noticed, and the column is left out.
  If the LLM quotes too few words ("South" of "in the South region"), the column is kept.
- It is empty if a list was only asked for by a condition, as in "which orders have revenue over 1000?" with just Revenue
  selected.
- Row search applies no conditions, so it keeps every selected column, including Date for "late deliveries in March".

### Limits of chat

- **A question may need up to five LLM calls:** selection and conditions, each asked at most twice, and the narrative. Even
  questions about text documents cost a selection call if the org has spreadsheets. [Routing by
  intent](safety-pipeline.md#routing) doesn't change that, because a message alone often doesn't show which kind of file has
  the answer. It only spares small talk, billing questions and unsupported requests. Classifying the intent can take one more call.
  `tokens_used` only counts the last call.
- If the selection wrongly picks a table with confidence, text documents that know the answer aren't consulted.
- All columns of all spreadsheets go into one prompt. If that exceeds the model's limit, only the deterministic match is
  left.

## Row lookup

### Reading the conditions

- The LLM isn't asked if the names in the selection, the planned computation and filler words explain the whole question.
- Otherwise it returns JSON with the conditions, the parts it can't express, and the words that don't matter. Conditions
  and unsupported parts must quote the question.
- **Every word must be in one of these.** Numbers, months, negations, comparisons, "per", "maximum" and similar words
  can't be dismissed as irrelevant. This list is English.
- A condition is also rejected if it doesn't fit the column's type, mentions a number, month or cell value that no filter
  uses, offers alternatives ("North or South"), or reverses a "not".
- A rejected answer is asked for once more, with the reason. What is still wrong then is `unresolved`.

| Column type | Conditions |
|---|---|
| `integer`, `float` | all operators |
| `datetime` | a day, month or year; everything but "not in" |
| `time` | all operators |
| `string`, `mixed` | equal or not equal to a text |
| `boolean` | true or false |
| `duration`, `empty` | only blank or not blank |

### Checking against the data

- Text is matched regardless of case and spacing, and the filter uses the spelling of the cells. A text that doesn't
  occur, or occurs in several spellings, is unresolved.
- A month without a year is only used if the column's dates leave one possible year. Otherwise the years are reported.
- With an aggregation, a selected column that is neither computed nor filtered is unresolved: it is a group or a second value.
- A table without stored rows is unresolved, not a count of 0. That includes another org's document, and spreadsheets
  processed before STORY-029.

### Large tables

Up to 50,000 rows (`MAX_LOADED_ROWS`) are loaded and computed with pandas, adding as decimals so that the result equals
the store's. If more rows match, the store computes the value; listing them, or adding up a `mixed` column, is
unresolved. In a table with more rows than that, text must be written exactly as in the cells, and a month needs a year.

### Not supported

Reported as unresolved: values per group, maximum, minimum, distinct counts, rankings, several values at once,
alternatives, and times relative to today.

### Limits

- The checks catch omissions, not every misreading. A model that calls an unusual condition irrelevant, or picks the
  wrong operator for "over", isn't noticed. `filters` shows what was applied, so show it with the answer.
- The question, and the names, descriptions and sample values of the selected columns, are sent to the LLM unmasked.

## Row search

### Indexing

- `ingestion.index_table_rows(document_id, org_id)`, in `app.workers.ingestion_tasks`, runs `RowIndexer`. It is queued
  once the rows are stored, together with column profiling.
- **`ready` doesn't mean searchable by meaning.** Indexing never changes `Document.status`, so an embedding outage doesn't
  keep the values of a spreadsheet from being looked up. It is retried, then dead-lettered; queue the task again to repair it.
- Each row becomes a text: `Table: <sheet or file name>`, then `<column>: <value>` per line. Blank cells and blank rows are
  left out. A row over 1,000 characters is split into several chunks, all naming the table and column. Names are cut to
  100 characters.
- The chunks go into the same vector store as other documents, with `kind`, `table_name` and `row_index` added, see
  [embeddings and vector store](embeddings-and-vectorstore.md#behaviour-worth-knowing).
- The document's old vectors are deleted first. Chunks are embedded and stored 256 at a time, so only those vectors are in
  memory. The document's first chunk is stored last, which marks the index as complete.
- **Tables over 50,000 rows (`MAX_INDEXED_ROWS`) are not indexed**, and a warning is logged. This limits embedding cost and
  vector storage. The other tables of the file still are.
- If the document is deleted meanwhile, the task notices before the next batch or at its end, and removes what it stored.
- Spreadsheets processed before STORY-032 aren't indexed until `index_table_rows` is queued for them.

### Searching

- The rows are complete, not just the selected columns, since a remark alone doesn't say which order it is about.
- At most 20 rows are returned (`MAX_SIMILAR_ROWS`). There is no minimum similarity, because a sensible value depends on
  the embedding model: unrelated rows are returned if nothing better exists.
- Unresolved, with a reason: no stored rows, a table too large to index, or an index that is missing or incomplete.
- `TabularAnswerError` means that the embedding provider or the vector store failed.
- The search is limited to the org, the document and the table. The cells come from the tabular store, which checks the
  org again.

### Limits

- Conditions are not applied: "late deliveries in March" also returns other months. `filters` is always empty.
- It can't find *all* matching rows, only the closest ones. In large tables Qdrant's search is approximate too: with
  10,000 random vectors it returned about 95% of the true closest 20.
- `SemanticRetriever` leaves rows out on purpose: many similar rows would crowd out other documents, and a few of them would
  give wrong totals that look right. Chat only finds them through `TabularRetriever`.
- All cells of indexed tables are sent to the embedding provider unmasked.

## Config knobs

None added; the limits above are constants. The LLM passed in uses `system_config.llm.*`; the call sets its own temperature
(0) and output limit (1,000 tokens). Row search uses the
[embedding and vector store keys](embeddings-and-vectorstore.md#config-knobs). See [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/processing/test_row_lookup.py -q` — filters and aggregations, everything that must not give
  a value, sheets with equal columns, unusable LLM answers.
- `pytest tests/integration/db/postgres/test_row_lookup.py -q` (needs Docker) — a parsed CSV in Postgres: the same values
  with pandas and computed by the store, and isolation between orgs.

- `pytest tests/unit/domain/processing/test_row_search.py -q` — relevant rows first, one sheet only, long rows, missing,
  partial and too large indexes, outages, batches, deletion, the text of a row.
- `pytest tests/unit/workers/test_ingestion_tasks.py -q` — the indexing task: repeated, failed, deleted meanwhile.
- `pytest tests/integration/vectorstore -q` (needs Docker) — row search in Qdrant; rows are kept out of chat's retriever.
- `pytest tests/integration/documents/test_upload_processing.py -q` (needs Docker) — upload through a real worker to
  rows found by meaning, and isolation between orgs.

- `pytest tests/unit/domain/retrieval/test_tabular_retriever.py -q` — choice of mode, several files, filters, low
  confidence, failures, file names in questions, and the fallback to text documents.
- `pytest tests/integration/chat/test_spreadsheet_chat.py -q` (needs Docker) — upload a CSV, ask, and get the complete
  Markdown answer, for both modes; the `table` of the sources, for CSV and Excel; also made-up numbers, unsupported questions, streaming, and other orgs. The bodies of
  the background tasks are awaited directly instead of going through Celery.

The LLM is scripted and embeddings are fakes that compare words. The tests prove how their results are checked and used,
not how well a real model reads a question or recognizes similar meaning.

## Story references

- STORY-031 — `TabularAnswerer`, `RowLookupAnswerer`, `FilterExtractor`.
- STORY-032 — `SerializedRowRetriever`, `RowIndexer`, `TabularAnswer.scores`.
- STORY-033 — `TabularRetriever`, `TableResult`, `TabularFirstRetriever`, and their use in chat.
- STORY-033A — `TabularAnswer.source_columns`.
