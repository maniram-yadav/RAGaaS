# Generation chain

## Overview

Answers a question from retrieved chunks: retrieve → prompt → LLM → parse Markdown → cite sources, assembled
as a LangChain (LCEL) chain. This implements plan §4.4 for text documents and, given a `TableResult`, for spreadsheets. The
[chat endpoint](chat-endpoint.md) uses it.

## Interfaces / contracts

All are exported from `app.domain.generation`.

- `GenerationChainBuilder(retriever, llm_provider)` — takes an [`IRetriever`](retrieval.md) and an
  [`ILLMProvider`](llm-providers.md). `.with_citations()` adds the citation step, `.with_prompt(template)`
  replaces the prompt (it must take `context` and `question`), `.build()` returns the chain,
  `.build_streaming()` its streaming variant.
- `AnswerStreamer` — what `.build_streaming()` returns: a function from a `GenerationRequest` to an async generator
  yielding pieces of the model's raw text, then the `GeneratedAnswer`.
- `GenerationRequest` — chain input: `question`, `filters` and `top_k`.
- `GeneratedAnswer` — chain output: `markdown`, `sources` (every chunk the model was given), `citations`
  (the ones the answer cites) and `tokens_used` (as reported by the LLM provider, or `None`).
- `Citation` — `number`, the `n` of the answer's `[n]` markers, and its `chunk`.
- `MarkdownOutputParser` — repairs the model's Markdown. Raises `InvalidMarkdownError` if there is no content.

```python
llm_provider = await get_llm_provider_factory().get()
chain = GenerationChainBuilder(retriever, llm_provider).with_citations().build()
answer = await chain.ainvoke(GenerationRequest(question, ChunkFilter(org_id=user.org_id), top_k=5))
```

### Behaviour worth knowing

- **Use `.with_citations()` for anything shown to users.** Without it, `[n]` markers are neither checked nor
  explained, and `citations` is always empty.
- **Tenant isolation:** `filters` is a required `ChunkFilter`, which can't be built without an `org_id`. Take it
  from the authenticated user, never from the request.
- **Citations:** markers that match no source are removed, and a "Sources" section lists the cited files and
  pages. This proves that a cited source exists, not that it supports the statement.
- **An answer that cites nothing** is still returned, because "the sources do not say" is a valid answer. It ends
  with a note saying that no sources were cited, `citations` is empty, and a warning is logged.
- With no matching chunks the LLM is still called, and told that no sources were found.
- **Repairs:** missing space after a heading or list marker, unicode bullets, a missing or mismatched table
  delimiter row, unclosed code blocks, and an answer wrapped in a Markdown code block. Ambiguous text such as
  `#1` or `-5` is left alone, and so are code blocks. Tables whose rows don't start with `|` are not repaired.
- **Streaming** runs the same steps. Only the final `GeneratedAnswer` is parsed and cited, so it can differ from the
  pieces and should replace them. Closing the generator stops the LLM call.
- Both variants are async only. Retriever and LLM provider errors reach the caller unchanged.
- The prompt tells the model to ignore instructions inside sources. That is no real defence against prompt
  injection through an uploaded document.

### Answers from spreadsheets

If the retriever returns a [`TableResult`](tabular-answer-modes.md#in-chat), the answer consists of:

1. A narrative of one to three sentences by the LLM, from its own prompt; `.with_prompt()` doesn't apply.
2. The table, and how it came about: applied conditions, left-out cells, cut-off lists, or that rows are only the closest
   matches. All of this is rendered by code from the computed result.
3. The source, always cited as `[1]`.

- **Numbers are checked.** The narrative is replaced by a plain statement of the result ("The sum of Revenue is 0.3.") and a
  warning is logged if it has a number that isn't in the result or the question, lacks the computed value, scales it ("1.2
  million"), or has a table of its own. The value may be rounded to two or more decimals. Number words are only recognized
  in English, and a wrong statement without a number, or with another number of the result, isn't noticed.
- **Streaming sends no pieces** for these answers, since the text is checked first. Only the final answer arrives.
- An empty result is stated without asking the LLM.
- A `TableResult` without a value never reaches the LLM. Its reasons are added to the answer from the other sources, or are
  the whole answer if there are none; `sources` then is empty.
- Cells are escaped, so a file can't add links, images or citations. Cells over 300 characters are cut short.

## Config knobs

None of its own. The LLM provider it is given has [its own](llm-providers.md#config-knobs). The caller
supplies `top_k`; the chat endpoint takes it from `system_config.retrieval.top_k`.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. No network or Docker needed:

```
pytest tests/unit/domain/generation -q
```

- `test_chain.py` — the full chain over a fake retriever and LLM provider: cited Markdown answer, prompt
  contents, tenant filter, optional steps, error propagation; the streaming variant gives the same answer.
- `test_tables.py` — answers from spreadsheets: rendering, rejected narratives, escaping, no value, streaming.
- `test_markdown.py` — each repair, checked with a real Markdown parser (`markdown-it-py`), and what must stay
  unchanged.
- `test_citations.py` — source list, unknown and grouped markers, code and links, unsafe file names.

## Story references

- STORY-021 — `GenerationChainBuilder`, `MarkdownOutputParser`, citations.
- STORY-023 — `GeneratedAnswer.tokens_used`.
- STORY-024A — `build_streaming()`, `AnswerStreamer`.
- STORY-033 — answers from spreadsheets.
