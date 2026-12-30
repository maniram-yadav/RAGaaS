"""Unit tests for `PiiMaskingHandler` (STORY-038). All secrets are made up."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
import traceback
from uuid import uuid4

import pytest

from app.domain.safety import MessageContext, SafetyPipelineRunner
from app.domain.safety import pii_masking as module
from app.domain.safety.pii_masking import PiiMaskingError, PiiMaskingHandler

# Put together here so that secret scanners don't take them for real keys.
STRIPE_KEY = "sk_" + "live_" + "EXAMPLE0123456789example"
GITHUB_TOKEN = "gh" + "p_" + "EXAMPLE0123456789EXAMPLE0123456789ex"
SLACK_TOKEN = "xox" + "b-" + "000000000000-EXAMPLEexample"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
JWT = "eyJ" + "hbGciOiJub25lIn0.eyJzdWIiOiJleGFtcGxlIn0.c2lnbmF0dXJl"
PRIVATE_KEY = "-----BEGIN " + "PRIVATE KEY-----\nRVhBTVBMRQ==\n-----END " + "PRIVATE KEY-----"


def message(text: str) -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=text)


async def mask(text: str) -> tuple[str, dict[str, int]]:
    """Return the masked text and the counts by category."""
    result = await PiiMaskingHandler().handle(message(text))
    assert result.rejection is None
    assert result.masked_entities is not None
    for entity in result.masked_entities:
        assert entity.keys() == {"category", "count"}
    return result.text, {entity["category"]: entity["count"] for entity in result.masked_entities}


@pytest.mark.parametrize(
    ("text", "masked", "category"),
    [
        ("Mail bob.o+x@mail.example.com.", "Mail ***MASKED***.", "email"),
        ("From bob@files.corp.internal", "From ***MASKED***", "email"),
        ("Call (202) 555-0123 now", "Call ***MASKED*** now", "phone"),
        ("I'm at 202-555-0123", "I'm at ***MASKED***", "phone"),
        ("I'm at +44 20 7946 0958", "I'm at ***MASKED***", "phone"),
        ("I'm at +33 1 23 45 67 89", "I'm at ***MASKED***", "phone"),
        ("My phone is 2025550123", "My phone is ***MASKED***", "phone"),
        ("Card 4111 1111 1111 1111 12/27", "Card ***MASKED*** 12/27", "card_number"),
        ("Card 5555-5555-5555-4444", "Card ***MASKED***", "card_number"),
        ("Card 2223003122003222", "Card ***MASKED***", "card_number"),
        ("Card 3782 822463 10005", "Card ***MASKED***", "card_number"),
        ("Card 4111\u00a01111\u00a01111\u00a01111", "Card ***MASKED***", "card_number"),
    ],
)
async def test_personal_data_is_masked(text: str, masked: str, category: str) -> None:
    assert await mask(text) == (masked, {category: 1})


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("Use sk-live-EXAMPLE0123456789", "Use sk-live-***MASKED***"),
        ("Use sk-proj-EXAMPLE_0123-456789", "Use sk-proj-***MASKED***"),
        ("Use sk-EXAMPLE0123456789example", "Use sk-***MASKED***"),
        (f"Use {STRIPE_KEY}!", "Use sk_live_***MASKED***!"),
        (f"Use {GITHUB_TOKEN}", "Use ghp_***MASKED***"),
        (f"Use {SLACK_TOKEN}", "Use xoxb-***MASKED***"),
        (f"Use {AWS_KEY}", "Use AKIA***MASKED***"),
        (f"Use {JWT}", "Use ***MASKED***"),
        ("Authorization: Bearer abcdefgh01234567", "Authorization: Bearer ***MASKED***"),
        ("X_API_KEY=example-value", "X_API_KEY=***MASKED***"),
        ('{"client_secret": "example-value"}', '{"client_secret": "***MASKED***"}'),
        ("My API key is abcd1234efgh", "My API key is ***MASKED***"),
        ("api key: sk-live-EXAMPLE0123456789", "api key: sk-live-***MASKED***"),
        (f"Is this ok?\n{PRIVATE_KEY}\nThanks", "Is this ok?\n***MASKED***\nThanks"),
        (PRIVATE_KEY[:40], "***MASKED***"),
        ("-----BEGIN RSA " + PRIVATE_KEY[11:], "***MASKED***"),
    ],
)
async def test_api_keys_and_tokens_are_masked_but_keep_a_known_prefix(
    text: str, masked: str
) -> None:
    assert await mask(text) == (masked, {"api_key": 1})


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("password: hunter2", "password: ***MASKED***"),
        ("PASSWORD : hunter", "PASSWORD : ***MASKED***"),
        ("DB_PASSWORD=x", "DB_PASSWORD=***MASKED***"),
        ("password:\nhunter2", "password:\n***MASKED***"),
        ("user bob, pass: hunter", "user bob, pass: ***MASKED***"),
        ("My password is hunter", "My password is ***MASKED***"),
        ("The password is: hunter", "The password is: ***MASKED***"),
        ("My password is correct-horse", "My password is ***MASKED***"),
        ("The password for the admin panel is hunter", None),
        ('password: "correct horse staple" works', 'password: "***MASKED***" works'),
        ('{"password": "a b", "user": "bob"}', '{"password": "***MASKED***", "user": "bob"}'),
        ("Log in with password hunter22", "Log in with password ***MASKED***"),
        ("I set my password to Winter2024", "I set my password to ***MASKED***"),
        ("ftp://bob:hunter@files/x", "ftp://bob:***MASKED***@files/x"),
    ],
)
async def test_passwords_are_masked(text: str, masked: str | None) -> None:
    expected = masked or text.replace("hunter", "***MASKED***")
    assert await mask(text) == (expected, {"password": 1})


@pytest.mark.parametrize(
    "text",
    [
        "Where is order 2025550123, or invoice 10482937?",
        "Was 12 500 000 or 1,234,567.89 paid on 2024-01-15 or 15.01.2024 at 10:30?",
        "Did it fail at 15.01.2024 10:30 or 2024-01-15 10:30:00?",
        "Compare 2021 2022 2023 2024 with 100 200 300 400",
        "Is 4111 1111 1111 1112 a tracking number?",
        "Order 4111111111111112, created at 1700000000000",
        "ISBN 978-3-16-148410-0 and IP 192.168.100.200",
        "Upgrade react@18.2.0 and tell @bob",
        "What is the password policy, and why is my password not working?",
        "The password is required. Is the password case-sensitive?",
        "Does password sha256 hashing help? How do I reset my password to log in?",
        "My API key is invalid and the access token is automatically refreshed",
        "How many tokens does a task-force-of-2024-people cost?",
        "Who is Jane Smith from Berlin?",
    ],
)
async def test_ordinary_text_is_left_alone(text: str) -> None:
    assert await mask(text) == (text, {})


async def test_every_secret_of_a_message_is_masked_and_counted() -> None:
    text = (
        "bob@example.com and amy@example.com paid with 4111 1111 1111 1111, "
        "password: hunter2 key sk-live-EXAMPLE0123456789 phone 202-555-0123"
    )

    assert await mask(text) == (
        "***MASKED*** and ***MASKED*** paid with ***MASKED***, "
        "password: ***MASKED*** key sk-live-***MASKED*** phone ***MASKED***",
        {"email": 2, "card_number": 1, "password": 1, "api_key": 1, "phone": 1},
    )


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("password: bob@example.com!x", "password: ***MASKED***"),
        ("db://bob:hunter@db.example.com/x", "db://bob:***MASKED***/x"),
    ],
    ids=["contained", "partial"],
)
async def test_overlapping_matches_are_masked_as_one(text: str, masked: str) -> None:
    assert await mask(text) == (masked, {"password": 1})


async def test_the_raw_values_do_not_leak(caplog: pytest.LogCaptureFixture) -> None:
    secrets = ["bob@example.com", "4111111111111111", "hunter2", "EXAMPLE0123456789", "2025550123"]
    text = (
        "bob@example.com, card 4111111111111111, password: hunter2, "
        "sk-live-EXAMPLE0123456789, call 2025550123"
    )

    with caplog.at_level(logging.DEBUG):
        result = await SafetyPipelineRunner([PiiMaskingHandler()]).run(message(text))

    audit = json.dumps(result.masked_entities)
    assert result.masked_entities is not None
    assert {entity["category"] for entity in result.masked_entities} == {
        "email",
        "card_number",
        "password",
        "api_key",
        "phone",
    }
    for secret in secrets:
        assert secret in text
        assert secret not in result.text
        assert secret not in audit
        assert secret not in repr(result)
        assert secret not in caplog.text


async def test_a_failure_stops_the_message_without_quoting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(text: str) -> None:
        raise ValueError(f"Can't read {text}")

    monkeypatch.setattr(module, "_find", fail)

    context = message("hunter2")

    with pytest.raises(PiiMaskingError) as error:
        await SafetyPipelineRunner([PiiMaskingHandler()]).run(context)

    assert "ValueError" in str(error.value)
    assert "hunter2" not in "".join(traceback.format_exception(error.value))


async def test_masking_twice_changes_nothing_more() -> None:
    once, _ = await mask("password: hunter2, api key: sk-live-EXAMPLE0123456789, bob@example.com")

    assert (await mask(once))[0] == once


async def test_the_search_runs_outside_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[threading.Thread] = []

    def find(text: str) -> list[tuple[int, int, str]]:
        threads.append(threading.current_thread())
        return []

    monkeypatch.setattr(module, "_find", find)
    await mask("Hello")

    assert threads and threads[0] is not threading.current_thread()


async def test_concurrent_messages_are_kept_apart() -> None:
    handler = PiiMaskingHandler()
    texts = [f"{i} user{i}@example.com" if i % 2 else f"{i} hello" for i in range(20)]

    results = await asyncio.gather(*(handler.handle(message(text)) for text in texts))

    for i, result in enumerate(results):
        assert result.text == (f"{i} ***MASKED***" if i % 2 else f"{i} hello")
        assert result.masked_entities == ([{"category": "email", "count": 1}] if i % 2 else [])


def test_nothing_is_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network access")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    _, categories = module._mask("bob@example.com, call 2025550123")

    assert set(categories) == {"email", "phone"}


@pytest.mark.parametrize(
    "part",
    ["a", "a@", "a.", "1", "1 ", "(", "-", " ", "password ", 'password "', "password for a ", "sk-",
     "eyJ", "://a:", "api key is ", "202-555-0123 ", "-----BEGIN PRIVATE KEY-----"],
)  # fmt: skip
def test_repetitive_text_is_searched_quickly(part: str) -> None:
    text = "password " + part * (4000 // len(part))

    started = time.perf_counter()
    module._mask(text)

    assert time.perf_counter() - started < 5
