"""What is specific to `AzureOpenAIProvider`; `tests/contract` covers the rest."""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from app.domain.generation import LLMProviderError
from app.infrastructure.llm.azure_openai_provider import AzureOpenAIProvider
from tests.contract.llm_backends import SECRET, FakeAzureOpenAI


@pytest.mark.parametrize("suffix", ["", "/", "/openai/v1", "/openai/v1/"])
async def test_calls_the_v1_api_of_the_resource(suffix: str) -> None:
    api = FakeAzureOpenAI()
    provider = AzureOpenAIProvider(
        api_key=SecretStr(SECRET),
        endpoint=f"https://my-resource.openai.azure.com{suffix}",
        model="my-deployment",
        temperature=0,
        max_tokens=1,
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(api)),
    )

    await provider.generate("hello")
    _ = [piece async for piece in provider.stream("hello")]

    for request in api.http_requests:
        assert str(request.url) == (
            "https://my-resource.openai.azure.com/openai/v1/chat/completions"
        )
        assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert [sent.model for sent in api.requests] == ["my-deployment"] * 2


async def test_errors_name_azure() -> None:
    api = FakeAzureOpenAI()
    api.status = 401

    with pytest.raises(LLMProviderError, match="^Azure OpenAI generation request failed"):
        await api.provider().generate("hello")


@pytest.mark.parametrize(
    ("api_key", "endpoint", "variable"),
    [
        ("", "https://my-resource.openai.azure.com", "AZURE_OPENAI_API_KEY"),
        ("key", "", "AZURE_OPENAI_ENDPOINT"),
    ],
)
def test_missing_credentials_are_a_clear_error(api_key: str, endpoint: str, variable: str) -> None:
    with pytest.raises(LLMProviderError, match=variable):
        AzureOpenAIProvider(SecretStr(api_key), endpoint, "my-deployment", 0, 1)
