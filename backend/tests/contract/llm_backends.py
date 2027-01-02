"""The LLM providers the `ILLMProvider` contract runs against, each over a fake of its API.

The HTTP transport is mocked rather than the SDKs, so the real LangChain and
vendor code runs without any network access. Another provider is one more
`FakeLLMApi` here and one more subclass of the contract.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

import httpx
from pydantic import SecretStr

from app.domain.billing.metering import MeteredLLMProvider
from app.domain.generation import ILLMProvider
from app.infrastructure.llm.anthropic_provider import AnthropicProvider
from app.infrastructure.llm.azure_openai_provider import AzureOpenAIProvider
from app.infrastructure.llm.ollama_provider import OllamaProvider
from app.infrastructure.llm.openai_provider import OpenAIProvider

#: Quoted by every error of a fake API, as real ones quote keys and prompts.
SECRET = "sk-test-very-secret"
MODEL, TEMPERATURE, MAX_TOKENS = "claude-haiku-4-5", 0.3, 256
PROMPT_TOKENS, OUTPUT_TOKENS = 120, 30


class Ending(Enum):
    """How a fake API ends its reply."""

    COMPLETE = auto()
    TOKEN_LIMIT = auto()
    CUT_OFF = auto()  # the stream just ends
    ERROR = auto()  # an error is reported in the middle of the stream
    CONNECTION_LOST = auto()


@dataclass(frozen=True)
class SentRequest:
    """What a provider asked for, independent of the vendor's format."""

    prompt: str
    model: str
    temperature: float | None
    max_tokens: int


class Body(httpx.AsyncByteStream):
    """A streamed response body; an `Exception` among the parts is raised."""

    def __init__(self, parts: Sequence[str | Exception]) -> None:
        self._parts = parts
        self.sent = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self._parts:
            if isinstance(part, Exception):
                raise part
            self.sent += 1
            yield part.encode()

    async def aclose(self) -> None:
        self.closed = True


class FakeLLMApi(ABC):
    """Answers every request with `pieces`, and records the requests."""

    def __init__(self) -> None:
        self.pieces: list[str] = ["ok"]
        self.ending = Ending.COMPLETE
        self.status = 200
        self.unreachable = False
        self.requests: list[SentRequest] = []
        self.http_requests: list[httpx.Request] = []
        self.bodies: list[Body] = []

    def provider(self, model: str = MODEL) -> ILLMProvider:
        return self.build(model, httpx.MockTransport(self))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.http_requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError(f"refused {SECRET}", request=request)
        sent = json.loads(request.content)
        self.requests.append(self.read(sent))
        if self.status != 200:
            return httpx.Response(self.status, json=self.error())
        if not self.is_streaming(sent):
            return httpx.Response(200, json=self.reply())
        self.bodies.append(Body(self.stream()))
        return httpx.Response(
            200, headers={"content-type": self.stream_type}, stream=self.bodies[-1]
        )

    stream_type = "text/event-stream"

    def is_streaming(self, sent: dict[str, Any]) -> bool:
        return sent.get("stream", False)

    def stream(self) -> list[str | Exception]:
        """One part per piece of text, then the ending."""
        parts: list[str | Exception] = [self.piece(text) for text in self.pieces]
        if self.ending is Ending.ERROR:
            parts.append(self.stream_error())
        elif self.ending is Ending.CONNECTION_LOST:
            parts.append(httpx.ReadError(f"reset {SECRET}"))
        elif self.ending is not Ending.CUT_OFF:
            parts.append(self.last())
        return parts

    @abstractmethod
    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider: ...

    @abstractmethod
    def read(self, sent: dict[str, Any]) -> SentRequest: ...

    @abstractmethod
    def reply(self) -> dict[str, Any]: ...

    @abstractmethod
    def piece(self, text: str) -> str: ...

    @abstractmethod
    def last(self) -> str: ...

    @abstractmethod
    def error(self) -> dict[str, Any]: ...

    @abstractmethod
    def stream_error(self) -> str: ...


def _sse(data: dict[str, Any] | str, event: str | None = None) -> str:
    lines = [f"event: {event}"] if event else []
    lines.append(f"data: {data if isinstance(data, str) else json.dumps(data)}")
    return "\n".join(lines) + "\n\n"


class FakeOpenAI(FakeLLMApi):
    _USAGE = {
        "prompt_tokens": PROMPT_TOKENS,
        "completion_tokens": OUTPUT_TOKENS,
        "total_tokens": PROMPT_TOKENS + OUTPUT_TOKENS,
    }
    _CHUNK = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m"}

    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider:
        client = httpx.AsyncClient(transport=transport)
        return OpenAIProvider(SecretStr(SECRET), model, TEMPERATURE, MAX_TOKENS, client)

    def read(self, sent: dict[str, Any]) -> SentRequest:
        [message] = sent["messages"]
        assert message["role"] == "user"
        return SentRequest(
            message["content"], sent["model"], sent.get("temperature"), sent["max_tokens"]
        )

    def reply(self) -> dict[str, Any]:
        message = {"role": "assistant", "content": "".join(self.pieces)}
        return {
            "id": "1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": self._finish_reason()}],
            "usage": self._USAGE,
        }

    def piece(self, text: str) -> str:
        return _sse({**self._CHUNK, "choices": [{"index": 0, "delta": {"content": text}}]})

    def last(self) -> str:
        choice = {"index": 0, "delta": {}, "finish_reason": self._finish_reason()}
        return (
            _sse({**self._CHUNK, "choices": [choice]})
            + _sse({**self._CHUNK, "choices": [], "usage": self._USAGE})
            + _sse("[DONE]")
        )

    def error(self) -> dict[str, Any]:
        return {"error": {"message": f"bad key {SECRET}", "code": "some_code"}}

    def stream_error(self) -> str:
        return _sse(self.error())

    def _finish_reason(self) -> str:
        return "length" if self.ending is Ending.TOKEN_LIMIT else "stop"


class FakeAzureOpenAI(FakeOpenAI):
    """Azure's `v1` API has the format of OpenAI's."""

    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider:
        return AzureOpenAIProvider(
            SecretStr(SECRET),
            "https://my-resource.openai.azure.com",
            model,
            TEMPERATURE,
            MAX_TOKENS,
            httpx.AsyncClient(transport=transport),
        )


class FakeMeteredOpenAI(FakeOpenAI):
    """OpenAI behind the decorator that counts tokens, which is how chat uses a provider."""

    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider:
        return MeteredLLMProvider(super().build(model, transport), self._count)

    @staticmethod
    async def _count(tokens: int) -> None:
        """Discard the number. That it is right is tested in `test_metering.py`."""


class FakeAnthropic(FakeLLMApi):
    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider:
        client = httpx.AsyncClient(transport=transport)
        return AnthropicProvider(SecretStr(SECRET), model, TEMPERATURE, MAX_TOKENS, client)

    def read(self, sent: dict[str, Any]) -> SentRequest:
        [message] = sent["messages"]
        assert message["role"] == "user"
        return SentRequest(
            message["content"], sent["model"], sent.get("temperature"), sent["max_tokens"]
        )

    def reply(self) -> dict[str, Any]:
        return {
            **self._message(),
            "content": [{"type": "text", "text": "".join(self.pieces)}],
            "stop_reason": self.stop_reason(),
            "usage": {"input_tokens": PROMPT_TOKENS, "output_tokens": OUTPUT_TOKENS},
        }

    def stream(self) -> list[str | Exception]:
        start, *rest = super().stream()
        assert isinstance(start, str)
        # The first count of output tokens is provisional, the last one is the total.
        usage = {"input_tokens": PROMPT_TOKENS, "output_tokens": 1}
        message = {**self._message(), "content": [], "stop_reason": None, "usage": usage}
        block = {"type": "text", "text": ""}
        opening = (
            self.event("message_start", message=message)
            + self.event("content_block_start", index=0, content_block=block)
            + self.event("ping")
        )
        return [opening + start, *rest]

    def piece(self, text: str) -> str:
        delta = {"type": "text_delta", "text": text}
        return self.event("content_block_delta", index=0, delta=delta)

    def last(self) -> str:
        return (
            self.event("content_block_stop", index=0)
            + self.event(
                "message_delta",
                delta={"stop_reason": self.stop_reason(), "stop_sequence": None},
                usage={"output_tokens": OUTPUT_TOKENS},
            )
            + self.event("message_stop")
        )

    def error(self) -> dict[str, Any]:
        return {
            "type": "error",
            "error": {"type": "overloaded_error", "message": f"bad key {SECRET}"},
        }

    def stream_error(self) -> str:
        return _sse(self.error(), "error")

    def stop_reason(self) -> str:
        return "max_tokens" if self.ending is Ending.TOKEN_LIMIT else "end_turn"

    def event(self, name: str, **data: Any) -> str:
        return _sse({"type": name, **data}, name)

    def _message(self) -> dict[str, Any]:
        return {
            "id": "1",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "stop_sequence": None,
        }


class FakeOllama(FakeLLMApi):
    stream_type = "application/x-ndjson"

    def build(self, model: str, transport: httpx.MockTransport) -> ILLMProvider:
        return OllamaProvider("http://ollama:11434", model, TEMPERATURE, MAX_TOKENS, transport)

    def read(self, sent: dict[str, Any]) -> SentRequest:
        [message] = sent["messages"]
        assert message["role"] == "user"
        options = sent["options"]
        return SentRequest(
            message["content"], sent["model"], options.get("temperature"), options["num_predict"]
        )

    def reply(self) -> dict[str, Any]:
        return json.loads(self._line("".join(self.pieces), **self._totals()))

    def piece(self, text: str) -> str:
        return self._line(text, done=False)

    def last(self) -> str:
        return self._line("", **self._totals())

    def error(self) -> dict[str, Any]:
        return {"error": f"failed on {SECRET}"}

    def stream_error(self) -> str:
        return json.dumps(self.error()) + "\n"

    def _line(self, text: str, **fields: Any) -> str:
        message = {"role": "assistant", "content": text}
        created = "2027-01-01T00:00:00Z"
        line = {"model": "m", "created_at": created, "message": message, **fields}
        return json.dumps(line) + "\n"

    def _totals(self) -> dict[str, Any]:
        return {
            "done": True,
            "done_reason": "length" if self.ending is Ending.TOKEN_LIMIT else "stop",
            "prompt_eval_count": PROMPT_TOKENS,
            "eval_count": OUTPUT_TOKENS,
        }
