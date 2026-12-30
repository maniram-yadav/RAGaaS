# Tabular answer modes

## Overview

Answers a question from the table and columns that [column selection](tabular-column-selection.md) chose. Implements the
row-lookup mode of plan §4.2: filter, sum, average, count or list the rows of the
[tabular store](tabular-store.md). An LLM only reads the conditions ("in March") out of the question. They are checked in
code, and the value is computed without the LLM. The other mode, semantic search over rows, is STORY-032. Nothing calls
this yet; STORY-033 will.

## Interfaces / contracts

In `app.domain.processing`:

- `TabularAnswerer.answer(question, document_id, org_id, selection, profiles)` — the interface of both modes. Raises
  `TabularAnswerError` if the question can't be worked on, e.g. in an LLM outage, and `ValueError` if the selection is
  for the other mode or doesn't fit the profiles.
- `TabularAnswer` — `table_name`, `columns`, `filters`, `row_count`, and either `aggregation` with `value`, or `rows`.
  - **Check `is_answered` first.** If anything is in `unresolved`, there is no value, no rows and no `row_count`.
  - `rows` holds at most 100 rows (`MAX_RESULT_ROWS`) with only the selected columns; `row_count` is the full number.
  - `value` is `None` for a sum or average if no matching row has a number.
  - `skipped_cells` counts cells left out of a sum or average because they aren't numbers, such as "N/A".
- `UnresolvedPart(text, reason)` — a part of the question that couldn't be used, with a reason that can be shown to the user.

Import these from their own modules, because re-exporting them would be an import cycle:

```python
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.row_lookup import RowLookupAnswerer

RowLookupAnswerer(store, FilterExtractor(llm))
```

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

## Config knobs

None added. The LLM passed in uses `system_config.llm.*`; the call sets its own temperature (0) and output limit (1,000
tokens). See [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/processing/test_row_lookup.py -q` — filters and aggregations, everything that must not give
  a value, sheets with equal columns, unusable LLM answers.
- `pytest tests/integration/db/postgres/test_row_lookup.py -q` (needs Docker) — a parsed CSV in Postgres: the same values
  with pandas and computed by the store, and isolation between orgs.

The LLM is scripted. The tests prove how its answers are checked and used, not how well a real model reads a question.

## Story references

- STORY-031 — `TabularAnswerer`, `RowLookupAnswerer`, `FilterExtractor`.
