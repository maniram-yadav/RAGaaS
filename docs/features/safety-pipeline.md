# Safety pipeline

## Overview

The framework for the checks an inbound chat message passes before retrieval and generation (plan §4.6): a
Chain of Responsibility that runs handlers in order and stops at the first one that rejects the message. So
far only the framework exists. The handlers are STORY-036 to STORY-042, and the chat endpoint doesn't use the
pipeline until STORY-044, so **messages are not checked yet**.

## Interfaces / contracts

All in `backend/app/domain/safety/pipeline.py`, exported from `app.domain.safety`:

- `PipelineHandler` — ABC with `async handle(context: MessageContext) -> MessageContext`. A handler changes
  the context, or returns a new one, for the next handler. It must not keep anything about a message in
  itself, because one instance serves concurrent messages.
- `MessageContext` — `org_id`, `user_id`, `text`, `intent`, `masked_entities` and `rejection`. `text` is
  left out of the `repr`, because it can contain secrets.
- `Rejection` — `code` (stable and machine-readable) and `message` (shown to the user). Neither may quote the
  user's text. Codes are plain strings, so a new handler doesn't have to extend a shared enum.
- `SafetyPipelineRunner(handlers)` — `async run(context) -> MessageContext`.

To add a check, write a `PipelineHandler` and put it in the list given to the runner. The runner doesn't
change, and the position in the list is the position in the pipeline.

What a caller has to know:

- **A rejection is a return value, not an exception.** Check `rejection` on the returned context before using
  the message.
- **Use the returned context**, not the one passed in: a handler may return a new one, and the old one can
  still hold unmasked text.
- **A rejected message may be unmasked**, if it was rejected before PII masking ran. Don't log or store its text.
- **An exception from a handler is not caught.** A failed check therefore never lets a message through. A
  handler that should tolerate an outage has to handle it itself.
- An empty list of handlers raises `ValueError`, so that a wiring mistake can't switch all checks off.

Each rejection is logged at `INFO` with the handler's class name, the org and the code, without the text.

## Config knobs

None. The order of the handlers is security-relevant (masking has to come before anything that sends the text
elsewhere), so it is set in code. The existing `safety.*` keys belong to STORY-040 and STORY-041; see
[docs/reference/configuration.md](../reference/configuration.md).

## Testing

- Location: `backend/tests/unit/domain/safety/test_pipeline.py`
- Run with: `pytest tests/unit/domain/safety` from `backend/`
- Covers, with fake handlers: order, passing on the returned context, rejection by the first, a middle and the
  last handler, an exception in a handler, a handler used without a runner, concurrent messages, and that the
  text stays out of the log and the `repr`.

## Story references

- STORY-035 — `PipelineHandler`, `MessageContext`, `Rejection` and `SafetyPipelineRunner`.
