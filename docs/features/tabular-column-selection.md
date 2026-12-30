# Tabular column selection

## Overview

Decides which table of a spreadsheet, and which of its columns and aggregation, answer a question. It also decides
whether the question is analytical or descriptive. Implements the Column Selection strategy of plan §4.2 and the
mitigation of plan §15: a deterministic match first, an LLM when that isn't confident, and a log entry for review.
[Chat](tabular-answer-modes.md#in-chat) uses it for every question of an org that has spreadsheets.

## Interfaces / contracts

In `app.domain.processing`:

- `ColumnSelectionStrategy.select(question, profiles)` — returns a `ColumnSelection`, or `None` if no column seems to
  answer the question. Raises `ColumnSelectionError` if it can't give an answer, e.g. in an LLM outage.
- `ColumnSelection` — `table_name` (the sheet, `None` for a CSV), `columns`, `mode`, `aggregation`, `confidence`.
  - `columns` holds every column the question needs, including those it filters or groups by, in table order. It is only
    empty when all rows are counted.
  - `aggregation` is an `Aggregation` of the [tabular store](tabular-store.md), or `None`.
  - `mode` is `AnswerMode.ANALYTICAL` or `AnswerMode.DESCRIPTIVE`.
  - `file_name` is set by `TabularRetriever`, so that a file named in the question isn't taken for a condition.
- The columns passed in may be from several documents if their table names are unique. `TabularRetriever` names them
  `<file>` or `<file>: <sheet>`.
- `load_column_profiles(document, repository)` — the columns to pass to `select`. A `ready` spreadsheet may have no
  [profiles](tabular-column-profiling.md); its columns then come from `Document.schema_json`, with a blank description.
- `EmbeddingMatchColumnSelector(embedding_provider)`, `FallbackColumnSelector(strategies)`, `MIN_CONFIDENCE`.

`LLMFunctionCallColumnSelector(llm_provider)` must be imported from `app.domain.processing.llm_column_selector`, because
re-exporting it would be an import cycle. Chat uses this chain:

```python
FallbackColumnSelector(
    [EmbeddingMatchColumnSelector(embeddings), LLMFunctionCallColumnSelector(llm)]
)
```

### Deterministic match

Every word of the question must be accounted for, and the word with the weakest match sets the confidence. A word that
isn't understood may be a condition ("in March"), and ignoring it would give a wrong answer that looks right.

| Match | Confidence |
|---|---|
| Whole column or table name | 1.0 |
| Whole sample value ("North") | 0.9 |
| Part of a column name that includes its last word, or part of a table name | 0.75 |
| Other word of a column name, or a word in a description | 0.5 |
| By embedding | cosine similarity |
| None | 0 |

- An ambiguous question gets at most 0.5: two columns or sheets fit equally well, two functions are asked for, or a
  number is asked for without saying how to compute it.
- `MIN_CONFIDENCE` is 0.7. It separates the kinds of match above. **It was not tuned on real questions.**
- Embeddings are only requested for words that keywords can't explain. If the provider fails, keywords decide alone.
- Filler and aggregate words are English, so questions in other languages normally go to the LLM.

### LLM fallback

- **No native function-calling.** `ILLMProvider` only generates text. The prompt declares a `select_columns` function
  with a JSON schema, and the model answers with its arguments as JSON.
- The answer is untrusted. Tables and columns are given by number, and an answer naming one that doesn't exist, a
  column of another table, or a sum over text is rejected. The question is asked once more, then `ColumnSelectionError`
  is raised.
- The model only says whether it is sure: yes counts as 0.9, no as 0.4.
- The question, column names, descriptions and up to three sample values per column are sent to the provider unmasked.

### Low-confidence picks

- If no strategy is confident, the last one that answered decides. **The pick is still returned**, so callers must
  compare its `confidence` with `MIN_CONFIDENCE`.
- Whenever the first strategy isn't confident, one warning `Low-confidence column selection: {json}` is logged, also if
  the LLM then was. It has the document id (`null` if there are several and none was picked), the question, each strategy's pick or error, the final pick, and the
  available columns (at most 100) without sample values.
- **The log contains the user's question**, which may include personal data.

### Limits

- One table per question; sheets are not joined.
- The selection doesn't say which rows to filter for, nor whether a column is for filtering or grouping.
- Maximum, minimum and distinct counts have no `Aggregation`, so `aggregation` is `None` for them.
- All columns are embedded again for each question that needs it, and all go into one LLM prompt. A very wide workbook
  can exceed the model's limit; the deterministic pick is then used.

## Config knobs

None added. The providers passed in use `system_config.llm.*` and `OPENAI_API_KEY`. The LLM call sets its own
temperature (0) and output limit (500 tokens). See [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`: `pytest tests/unit/domain/processing/test_column_selection_golden.py
tests/unit/domain/processing/test_column_selection.py -q`

- `test_column_selection_golden.py` — 15 fixed (schema, question) pairs in `golden/column_selection.json`, including a
  workbook whose sheets share a column name. In 11 the deterministic match must decide alone.
- `test_column_selection.py` — uncertain questions, embedding matches, unusable LLM answers, outages, the review log, and
  spreadsheets without profiles.

The other 4 golden cases use a scripted LLM, and embeddings are fakes. They prove the hand-over, validation and mapping, not
how well a real model chooses.

## Story references

- STORY-030 — the strategies, the fallback chain and the review log.
- STORY-033 — columns of several documents, `file_name`, and the use in chat.
