"""Unit tests for bantu_os.ai.service.AIService."""

from __future__ import annotations

import pytest

from bantu_os.ai.service import AIService
from bantu_os.core.kernel import Kernel
from bantu_os.core.kernel.providers.openrouter import OpenRouterProvider


class FakeKernel:
    def __init__(self, reply: str = "ok") -> None:
        self.reply = reply
        self.calls: list[tuple] = []

    async def process_input(self, text, system_prompt=None, **kwargs):
        self.calls.append((text, system_prompt))
        return self.reply


async def test_invoke_calls_kernel_with_agent_prompt():
    fake = FakeKernel("hello back")
    service = AIService(kernel=fake)
    service.register_agent("helper", "You are helpful.")
    service.set_active("helper")

    result = await service.invoke("hello")

    assert result == "hello back"
    assert fake.calls == [("hello", "You are helpful.")]


async def test_invoke_without_api_key_raises_clear_error(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    kernel = Kernel()
    kernel.llm.models[kernel.llm.active_model] = OpenRouterProvider(
        model="test-model", api_key=""
    )
    service = AIService(kernel=kernel)

    with pytest.raises(RuntimeError, match="OpenRouter API key not provided"):
        await service.invoke("hello")


def test_chat_sync_wrapper_returns_kernel_reply():
    fake = FakeKernel("sync reply")
    service = AIService(kernel=fake)

    assert service.chat("hello") == "sync reply"
