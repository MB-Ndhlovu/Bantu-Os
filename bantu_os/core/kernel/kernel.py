"""
Kernel wrapper for Bantu OS.

Provides a modular interface around an underlying chat LLM and optional tools.
The Kernel is intentionally lightweight and depends only on the internal
LLMManager (which itself uses pluggable providers like OpenAI, and later LLaMA).

Public methods:
- process_input(text, system_prompt=None, context=None, **gen_kwargs)
- generate_response(messages, **gen_kwargs)
- use_tool(name, **kwargs)
- agentic_loop(text, ...) — full agentic loop with tool call detection
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from ...config import settings
from ...memory import EmbeddingsProvider, Memory, OpenAIEmbeddingsProvider
from .llm_manager import LLMManager
from .providers.base import ChatMessage, GenerateResult

# Compiled once at module load — matches [TOOL_CALL] name args:{...} [/TOOL_CALL]
_TOOL_CALL_START_RE = re.compile(
    r"\[TOOL_CALL\]\s*([A-Za-z0-9_.-]+)\s+args:\s*",
    re.DOTALL,
)
_TOOL_CALL_END = "[/TOOL_CALL]"


class Kernel:
    """High-level orchestrator around the active LLM and tool registry.

    This class hides provider-specific details and exposes a clean surface
    for prompting and tool use. Swap providers via LLMManager without
    changing Kernel consumers.
    """

    def __init__(
        self,
        model_name: str = "default",
        provider: str = "openrouter",
        provider_model: str | None = None,
        api_key: str | None = None,
        tools: dict[str, Callable[..., Any]] | None = None,
        # Optional memory integration
        memory: Memory | None = None,
        memory_embeddings_provider: EmbeddingsProvider | None = None,
        memory_top_k: int = 3,
    ) -> None:
        self.llm = LLMManager()

        # Derive provider model and API key from settings if not provided
        resolved_model = provider_model or settings.DEFAULT_LLM_MODEL
        resolved_api_key = api_key or settings.LLM_API_KEY

        # Load provider instance under model_name key
        self.llm.load_model(
            model_name,
            provider=provider,
            model=resolved_model,
            api_key=resolved_api_key,
        )
        self.llm.set_active_model(model_name)

        # Simple tool registry: name -> callable
        self.tools: dict[str, Callable[..., Any]] = tools or {}

        # Optional Memory integration (kept disabled unless configured)
        self.memory: Memory | None = memory
        self.memory_top_k = memory_top_k
        if self.memory and memory_embeddings_provider is not None:
            self.memory.set_embeddings_provider(memory_embeddings_provider)
        # If a Memory instance was provided but no embeddings assigned, try OpenAI if key exists
        if (
            self.memory
            and self.memory.embeddings is None
            and (api_key or settings.LLM_API_KEY)
        ):
            try:
                provider = OpenAIEmbeddingsProvider(
                    api_key=api_key or settings.LLM_API_KEY
                )
                self.memory.set_embeddings_provider(provider)
            except (  # noqa: S110 - boundary catch
                Exception  # noqa: BLE001 - boundary catch
            ):
                # Silently skip if embedding provider cannot be initialized
                pass

    def register_tool(self, name: str, fn: Callable[..., Any]) -> None:
        """Register a callable tool that Kernel can invoke by name."""
        self.tools[name] = fn

    async def process_input(
        self,
        text: str,
        system_prompt: str | None = None,
        context: list[ChatMessage] | None = None,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> str:
        """Convenience method: build messages from raw text and generate.

        - text: the user's input string
        - system_prompt: optional system instruction for the model
        - context: optional prior messages in ChatMessage format
        Returns model text output.
        """
        messages: list[ChatMessage] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if context:
            messages.extend(context)

        # Retrieve relevant memory (if configured) and inject as an additional system message
        if self.memory and self.memory.embeddings is not None:
            try:
                results = await self.memory.retrieve_memory(
                    query=text, top_k=self.memory_top_k
                )
                if results:
                    mem_snippets = []
                    for r in results:
                        snippet = r.get("text") or ""
                        if snippet:
                            mem_snippets.append(f"- {snippet}")
                    if mem_snippets:
                        mem_block = "\n".join(mem_snippets)
                        messages.append(
                            {
                                "role": "system",
                                "content": f"Relevant memory items (most similar first):\n{mem_block}",
                            }
                        )
            except (  # noqa: S110 - boundary catch
                Exception  # noqa: BLE001 - boundary catch
            ):
                # If memory retrieval fails, continue without it
                pass

        messages.append({"role": "user", "content": text})

        result = await self.llm.generate(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        output_text = result.get("text", "")

        # Store interaction to memory (if configured)
        if self.memory and self.memory.embeddings is not None:
            try:
                await self.memory.store_text(text)
                if output_text:
                    await self.memory.store_text(output_text)
            except (  # noqa: S110 - boundary catch
                Exception  # noqa: BLE001 - boundary catch
            ):
                # Ignore memory store failures
                pass

        return output_text

    async def generate_response(
        self,
        messages: list[ChatMessage],
        temperature: float = 0.7,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> GenerateResult:
        """Low-level method: pass chat messages directly to the model."""
        return await self.llm.generate(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    def use_tool(self, name: str, /, **kwargs: Any) -> Any:
        """Invoke a registered tool by name with keyword arguments.

        Tools are plain Python callables. You can register async tools as well,
        but this method does not await them by design—keep the interface simple.
        If you need async tooling, either call it directly or add an async
        variant method.
        """
        if name not in self.tools:
            raise KeyError(f"Tool not found: {name}")
        return self.tools[name](**kwargs)

    async def use_tool_async(self, name: str, /, **kwargs: Any) -> Any:
        """Invoke a registered tool by name, awaiting if it is a coroutine.

        This is the async counterpart to ``use_tool``.  It detects whether
        the registered callable is async and awaits it accordingly.
        Raises ``KeyError`` if the tool is not registered.
        """
        if name not in self.tools:
            raise KeyError(f"Tool not found: {name}")
        result = self.tools[name](**kwargs)
        if hasattr(result, "__await__"):
            return await result
        return result

    async def run_tool_calls(self, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Execute a list of tool calls and return outcomes.

        ``calls`` is a list of dicts with required key ``name`` and
        optional key ``args`` (a dict of keyword arguments).

        Returns a parallel list of dicts:
            ``{"name": <str>, "result": <Any>}``  on success
            ``{"name": <str>, "error": <str>}``  on failure

        Example::

            calls = [{"name": "echo", "args": {"value": "ping"}}]
            outcomes = await kernel.run_tool_calls(calls)
        """
        outcomes = []
        for call in calls:
            if not isinstance(call, dict):
                outcomes.append(
                    {"name": "", "error": "Invalid tool call: expected an object"}
                )
                continue

            name = call.get("name", "")
            if not isinstance(name, str) or not name:
                outcomes.append(
                    {
                        "name": str(name),
                        "error": "Invalid tool call: name must be a non-empty string",
                    }
                )
                continue

            args = call.get("args", {})
            if not isinstance(args, dict):
                outcomes.append(
                    {
                        "name": name,
                        "error": f"Invalid args for {name}: expected an object",
                    }
                )
                continue

            if name not in self.tools:
                outcomes.append({"name": name, "error": f"Tool not found: {name}"})
                continue
            try:
                raw = self.tools[name](**args)
                resolved = await raw if hasattr(raw, "__await__") else raw
                outcomes.append({"name": name, "result": resolved})
            except Exception as exc:  # noqa: BLE001 - boundary catch
                outcomes.append({"name": name, "error": str(exc)})
        return outcomes

    @staticmethod
    def _parse_tool_calls(text: str) -> list[dict[str, Any]]:
        """Extract tool calls with dotted names and nested JSON arguments."""
        calls: list[dict[str, Any]] = []
        cursor = 0
        while True:
            match = _TOOL_CALL_START_RE.search(text, cursor)
            if match is None:
                break
            name = match.group(1)
            start = match.end()
            end = start
            if start < len(text) and text[start] == "{":
                depth = 0
                in_string = False
                escaped = False
                for index in range(start, len(text)):
                    char = text[index]
                    if in_string:
                        if escaped:
                            escaped = False
                        elif char == "\\":
                            escaped = True
                        elif char == '"':
                            in_string = False
                        continue
                    if char == '"':
                        in_string = True
                    elif char == "{":
                        depth += 1
                    elif char == "}":
                        depth -= 1
                        if depth == 0:
                            end = index + 1
                            break
            close = text.find(_TOOL_CALL_END, max(start, end))
            raw_args = text[start:end] if end > start else ""
            try:
                parsed_args = json.loads(raw_args)
                args = parsed_args if isinstance(parsed_args, dict) else {}
            except (TypeError, json.JSONDecodeError):
                args = {}
            calls.append({"name": name, "args": args})
            cursor = (
                close + len(_TOOL_CALL_END) if close >= 0 else max(end, match.end())
            )
        return calls

    async def agentic_loop(
        self,
        text: str,
        system_prompt: str | None = None,
        max_iterations: int = 5,
        temperature: float = 0.7,
        max_tokens: int | None = None,
    ) -> str:
        """Agentic loop: generate -> detect tool calls -> execute -> re-prompt.

        Keeps running until the LLM produces no more tool calls or max_iterations
        is reached. Tool results are injected back into the LLM context so it can
        reason about them and produce a final text response.

        Args:
            text: user input
            system_prompt: optional system-level instruction
            max_iterations: max tool-call rounds (default 5)
            temperature: generation temperature
            max_tokens: max generation tokens

        Returns:
            Final text response after all tool calls are resolved.
        """
        messages: list[ChatMessage] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        if max_iterations < 1:
            raise ValueError("max_iterations must be at least 1")

        messages.append({"role": "user", "content": text})
        output_text = ""

        for _ in range(max_iterations):
            result = await self.llm.generate(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            output_text = str(result.get("text") or "")

            calls = self._parse_tool_calls(output_text)
            if not calls:
                # No tool calls — return the text response
                return output_text

            # Execute tool calls and inject results into context
            outcomes = await self.run_tool_calls(calls)
            tool_results_text = "\n".join(
                f"Tool: {o['name']} | Result: {o.get('result', o.get('error', 'unknown'))}"
                for o in outcomes
            )
            messages.append({"role": "assistant", "content": output_text})
            messages.append(
                {"role": "system", "content": f"Tool results:\n{tool_results_text}"}
            )

        # Max iterations reached — return last output
        return output_text
