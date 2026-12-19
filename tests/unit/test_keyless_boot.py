"""Providers must construct without an API key; only a call needs one."""

import asyncio

import pytest

from bantu_os.core.kernel.providers.openai_chat import OpenAIChatProvider
from bantu_os.core.kernel.providers.openrouter import OpenRouterProvider


@pytest.mark.parametrize(
    "provider_cls, env_var",
    [
        (OpenRouterProvider, "OPENROUTER_API_KEY"),
        (OpenAIChatProvider, "OPENAI_API_KEY"),
    ],
)
def test_provider_constructs_without_key(monkeypatch, provider_cls, env_var):
    monkeypatch.delenv(env_var, raising=False)
    provider = provider_cls(model="test-model")
    assert provider.api_key == ""


@pytest.mark.parametrize(
    "provider_cls, env_var",
    [
        (OpenRouterProvider, "OPENROUTER_API_KEY"),
        (OpenAIChatProvider, "OPENAI_API_KEY"),
    ],
)
def test_generate_without_key_fails_clearly(monkeypatch, provider_cls, env_var):
    monkeypatch.delenv(env_var, raising=False)
    provider = provider_cls(model="test-model")
    with pytest.raises(RuntimeError, match=env_var):
        asyncio.run(provider.generate(messages=[{"role": "user", "content": "hi"}]))
