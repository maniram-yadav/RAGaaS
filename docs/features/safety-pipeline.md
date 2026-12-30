# Safety pipeline

## Overview

The framework for the checks an inbound chat message passes before retrieval and generation (plan §4.6): a
Chain of Responsibility that runs handlers in order and stops at the first one that rejects the message. So
far there are the framework and the first two handlers, schema validation and sanitization. The others are
STORY-038 to STORY-042, and the chat endpoint doesn't use the pipeline until STORY-044, so **messages are not checked
yet**.

## Interfaces / contracts

Exported from `app.domain.safety`. The framework is in `backend/app/domain/safety/pipeline.py`:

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

### Schema validation

`SchemaValidationHandler(max_length=4000)`, in `backend/app/domain/safety/schema_validation.py`, is meant to
be the first handler. It checks the text with Pydantic and rejects it with one of these codes:

| Code | When |
|---|---|
| `message_empty` | Nothing is left after removing the whitespace around the text |
| `message_too_long` | More than `max_length` characters (Unicode code points) are left |
| `message_malformed` | The text is missing, not a string, or not valid Unicode (a lone surrogate, which can't be stored or sent as UTF-8) |

It passes on the text without the whitespace around it, as `ChatMessageRequest` in `app/api/chat.py` already
does. That request model also refuses empty and malformed text, with a 422, but has no maximum length.

Control characters, including NUL, are not rejected here: sanitization removes them.

### Sanitization

`SanitizationHandler(max_length=4000, *, escape_html=False)`, in `backend/app/domain/safety/sanitization.py`,
is meant to run directly after schema validation, so that every later check sees the clean text. In order, it:

1. Turns every kind of line break (CRLF, CR, vertical tab, form feed, NEL, U+2028, U+2029) into a newline.
2. Removes all other control characters except tab, and invisible characters that can hide text or reorder its
   display: zero-width space, soft hyphen, byte order mark, bidirectional controls, annotation and tag characters.
3. Replaces full-width, half-width and styled forms (`ｉｇｎｏｒｅ`, `𝐢𝐠𝐧𝐨𝐫𝐞`) with the ordinary characters.
4. Removes zero-width joiners and non-joiners at the start or end of the text or next to an ASCII character.
   Elsewhere they stay, because emoji and Persian and Indic words need them.
5. Normalizes to NFC.

**Why not NFKC:** it changes meaning. `10²` would become `102`. Only the forms in step 3 are folded.

**Text that is empty or too long afterwards** is rejected with `message_empty` or `message_too_long`: the
result goes through `SchemaValidationHandler` again. Removal can empty a text, and NFC lengthens a few
characters. Give both handlers the same `max_length`.

**HTML is not escaped by default.** The plan says to escape "if rendered", and nothing inserts this text into
HTML as it is: the chat UI shows the question as a React text node, which React escapes, and renders the answer
with `react-markdown` with raw HTML disabled. Escaping here would show users `R&amp;D`, and give the LLM,
retrieval and the stored message something other than what the user wrote. So **the clean text can still
contain HTML**, and whatever renders it has to escape it. For a consumer that inserts the text into HTML
unescaped, `escape_html=True` escapes `& < > " '`, as the last step. The limit applies to the text before
escaping, since that is what the user typed.

Not covered: letters of other scripts that look like Latin ones (Cyrillic `а`), circled letters, and variation
selectors are left alone. Removing tag characters turns the flags of England, Scotland and Wales into a plain
black flag.

## Config knobs

- `safety.max_message_length` (env fallback `SAFETY_MAX_MESSAGE_LENGTH`) — the `max_length` of both
  handlers. Whoever builds them has to read it and pass it in; nothing does so until STORY-044.

`escape_html` is a constructor argument, not a config key: whether it is needed depends on the code that uses the text.

The order of the handlers is security-relevant (masking has to come before anything that sends the text
elsewhere), so it is set in code. The other `safety.*` keys belong to STORY-040 and STORY-041; see
[docs/reference/configuration.md](../reference/configuration.md).

## Testing

- Location: `backend/tests/unit/domain/safety/` (`test_pipeline.py`, `test_schema_validation.py`,
  `test_sanitization.py`)
- Run with: `pytest tests/unit/domain/safety` from `backend/`
- Schema validation: valid messages up to the limit, every rejection code, that a later handler isn't called
  after a rejection, and that the text isn't quoted in the rejection or the log.
- Sanitization: control and invisible characters, Unicode normalization, characters that must be kept, HTML
  with and without escaping, and text that is empty or too long afterwards.
- The framework, with fake handlers: order, passing on the returned context, rejection by the first, a middle and the
  last handler, an exception in a handler, a handler used without a runner, concurrent messages, and that the
  text stays out of the log and the `repr`.

## Story references

- STORY-035 — `PipelineHandler`, `MessageContext`, `Rejection` and `SafetyPipelineRunner`.
- STORY-036 — `SchemaValidationHandler`.
- STORY-037 — `SanitizationHandler`.
