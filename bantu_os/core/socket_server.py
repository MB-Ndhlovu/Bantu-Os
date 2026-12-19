"""
Unix socket server for Bantu-OS shell-to-kernel bridge.

Receives JSON commands from the Rust shell and routes them to the Kernel.
Supports two protocols:
  - Unix domain socket  (/tmp/bantu.sock)  — Rust shell connects here
  - TCP socket          (127.0.0.1:18792)  — future multi-client / telnet use

Protocol:
  Send JSON on one line, receive JSON on one line.
  Request (ai):    {"cmd": "ai", "text": "hello"}
  Request (intent):{"cmd": "intent", "text": "get my project ready to deploy"}
  Request (tool):  {"cmd": "tool", "tool": "file", "method": "read", "args": {"path": "/tmp/test.txt"}}
  Request (ping):  {"cmd": "ping"}
  Session commands: {"cmd": "login", "username": "alice"}
                    {"cmd": "logout"}
                    {"cmd": "whoami"}
                    {"cmd": "clear_history"}
                    {"cmd": "session_stats"}
  Session-id scoped (used by the HTTP API, which connects per request):
                    {"cmd": "logout", "session_id": "...", "session_token": "..."}
                    {"cmd": "session_status", "session_id": "...", "session_token": "..."}
                    {"cmd": "session_history", "session_id": "...", "session_token": "..."}
                    {"cmd": "clear_history", "session_id": "...", "session_token": "..."}
  Introspection:    {"cmd": "admin_list_sessions"}
                    {"cmd": "tools_list"}
                    {"cmd": "tool_schema", "tool": "file"}
  Response:         {"ok": true,  "result": <str>}
                    {"ok": false, "error":  <str>}

  `login` returns `session_id` and `session_token`. A request that names a
  session other than the one bound to its own connection must present that
  session's token; unknown and unauthorised session ids look identical.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import inspect
import json
import os
import secrets
import signal
import socket
import sys
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Optional

# Ensure the project root is on the path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from bantu_os.agents.agent_manager import AgentManager
from bantu_os.core.intent import IntentKernel
from bantu_os.core.intent.confirmation_gate import ConfirmationRequest
from bantu_os.core.intent.goal_planner import GoalPlanner
from bantu_os.core.kernel import Kernel
from bantu_os.core.session_manager import (
    BudgetExceededError,
    SessionError,
    SessionManager,
    UserSession,
)
from bantu_os.services.file_service import FileService
from bantu_os.services.network_service import NetworkService
from bantu_os.services.process_service import ProcessService
from bantu_os.services.sandboxed_file_service import SandboxedFileService

# Phase 2: Messaging, Fintech, Crypto
try:
    from bantu_os.services.crypto import CryptoWalletService
    from bantu_os.services.fintech import FintechService
    from bantu_os.services.messaging import MessagingService

    _PHASE2_AVAILABLE = True
except ImportError:
    _PHASE2_AVAILABLE = False

# Phase 3: IoT, Hardware
try:
    from bantu_os.services.hardware import HardwareService
    from bantu_os.services.iot import IoTService

    _IOT_AVAILABLE = True
    _HARDWARE_AVAILABLE = True
except ImportError:
    _IOT_AVAILABLE = False
    _HARDWARE_AVAILABLE = False


def _kernel_kwargs(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
) -> dict[str, str]:
    """Kernel keyword arguments for the options that were actually set."""
    kwargs: dict[str, str] = {}
    if provider:
        kwargs["provider"] = provider
    if model:
        kwargs["provider_model"] = model
    if api_key:
        kwargs["api_key"] = api_key
    return kwargs


def make_kernel(
    session: Optional[UserSession] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Kernel:
    """
    Build a Kernel with all services registered as tools.

    Services are registered as CLASSES (not instances) so each tool call
    instantiates a fresh service object with the caller's kwargs.

    If a session is provided, the Kernel gets session-aware memory injected.

    `provider`, `model` and `api_key` override the settings defaults when set.
    """
    kernel = Kernel(tools={}, **_kernel_kwargs(provider, model, api_key))

    kernel.register_tool("file", FileService)
    kernel.register_tool("process", ProcessService)
    kernel.register_tool("network", NetworkService)

    # Phase 2: wire messaging, fintech, crypto into the kernel
    if _PHASE2_AVAILABLE:
        kernel.register_tool("messaging", MessagingService)
        kernel.register_tool("fintech", FintechService)
        kernel.register_tool("crypto", CryptoWalletService)

    # Phase 3: wire IoT and Hardware into the kernel
    if _IOT_AVAILABLE:
        kernel.register_tool("iot", IoTService)
    if _HARDWARE_AVAILABLE:
        kernel.register_tool("hardware", HardwareService)

    # Inject session memory if available
    if session is not None and session.memory.embeddings is not None:
        kernel.memory = session.memory
        kernel.memory_top_k = 5

    print(
        "[kernel] Phase 2 services registered: messaging, fintech, crypto"
        if _PHASE2_AVAILABLE
        else "[kernel] Phase 2: not available"
    )
    if _IOT_AVAILABLE or _HARDWARE_AVAILABLE:
        registered = [
            _f
            for _f in [
                ("iot" if _IOT_AVAILABLE else None),
                ("hardware" if _HARDWARE_AVAILABLE else None),
            ]
            if _f
        ]
        print(f"[kernel] Phase 3 services registered: {', '.join(registered)}")

    return kernel


def make_agent_manager(
    session: Optional[UserSession] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
) -> AgentManager:
    kernel = make_kernel(session, **_kernel_kwargs(provider, model, api_key))
    agent = AgentManager(kernel=kernel)
    for name, fn in {
        "file": FileService,
        "process": ProcessService,
        "network": NetworkService,
    }.items():
        agent.register_tool(name, fn)
    if _PHASE2_AVAILABLE:
        agent.register_tool("messaging", MessagingService)
        agent.register_tool("fintech", FintechService)
        agent.register_tool("crypto", CryptoWalletService)
    if _IOT_AVAILABLE:
        agent.register_tool("iot", IoTService)
    if _HARDWARE_AVAILABLE:
        agent.register_tool("hardware", HardwareService)
    return agent


# ---------------------------------------------------------------------------
# Per-client protocol handler
# ---------------------------------------------------------------------------


class ShellProtocol(asyncio.Protocol):
    """
    asyncio Protocol for a line-buffered JSON socket session.

    State machine per connection:
      buffer -> accumulate bytes until '\n' -> decode JSON line -> process -> respond

    Sessions:
      Each connection has an optional session_id. Until the user logs in,
      they get a temporary guest session. After login, all AI requests are
      routed through their persistent UserSession (with memory + history).
    """

    __slots__ = (
        "session_manager",
        "loop",
        "transport",
        "buffer",
        "session_id",
        "session_token",
        "_session_tokens",
        "_provider",
        "_model",
        "_api_key",
        "_kernel",
        "_session",
        "_agent_manager",
        "_intent_kernel",
        "_pending_confirmations",
        "_confirm_futures",
    )

    def __init__(
        self,
        session_manager: SessionManager,
        loop: asyncio.AbstractEventLoop,
        session_tokens: Optional[dict[str, str]] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> None:
        self.session_manager = session_manager
        self.loop = loop
        self.transport: Optional[asyncio.Transport] = None
        self.buffer: bytearray = bytearray()
        self.session_id: Optional[str] = None
        self.session_token: Optional[str] = None
        # session_id -> access token, shared by every connection of the server
        self._session_tokens: dict[str, str] = (
            session_tokens if session_tokens is not None else {}
        )
        # LLM provider options from the server CLI (None = settings defaults)
        self._provider = provider
        self._model = model
        self._api_key = api_key
        self._kernel: Optional[Kernel] = None
        self._session: Optional[UserSession] = None
        self._agent_manager: Optional[AgentManager] = None
        self._intent_kernel: Optional[IntentKernel] = None
        # step_id -> asyncio.Future[str] that the next `confirm` cmd will resolve.
        self._pending_confirmations: dict[str, asyncio.Future] = {}

    def _llm_kwargs(self) -> dict[str, str]:
        """Provider options this connection's kernels are built with."""
        options = {
            "provider": self._provider,
            "model": self._model,
            "api_key": self._api_key,
        }
        return {name: value for name, value in options.items() if value}

    @property
    def kernel(self) -> Kernel:
        if self._kernel is None:
            self._kernel = make_kernel(self._session, **self._llm_kwargs())
        return self._kernel

    @property
    def agent_manager(self) -> AgentManager:
        if self._agent_manager is None:
            self._agent_manager = make_agent_manager(
                self._session, **self._llm_kwargs()
            )
        return self._agent_manager

    @property
    def intent_kernel(self) -> IntentKernel:
        if self._intent_kernel is None:
            kernel = self.kernel
            agent_manager = self.agent_manager
            self._intent_kernel = IntentKernel(
                agent_manager=agent_manager,
                planner=GoalPlanner(
                    llm_manager=getattr(kernel, "llm", None),
                    available_tools=getattr(agent_manager, "tools", {}).keys(),
                    memory=getattr(kernel, "memory", None),
                    memory_top_k=getattr(kernel, "memory_top_k", 3),
                ),
                memory=getattr(kernel, "memory", None),
                memory_top_k=getattr(kernel, "memory_top_k", 3),
            )
        return self._intent_kernel

    def connection_made(self, transport: asyncio.Transport) -> None:
        self.transport = transport

    async def _resolve_session(
        self, request: dict
    ) -> tuple[Optional[UserSession], Optional[dict]]:
        """Resolve the session a request refers to, enforcing access.

        A request naming this connection's own session needs no token; any
        other session id must present the token issued to it by `login`.
        Unknown and unauthorised ids return the same error so session ids
        cannot be probed.
        """
        session_id = request.get("session_id") or self.session_id
        if session_id and session_id == self.session_id and self._session is not None:
            return self._session, None
        if not session_id:
            return None, {"ok": False, "error": "session_id is required"}

        expected = self._session_tokens.get(session_id)
        provided = str(request.get("session_token") or "")
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            return None, {"ok": False, "error": f"Session not found: {session_id}"}
        try:
            session = await self.session_manager.get_session(session_id)
        except SessionError:
            return None, {"ok": False, "error": f"Session not found: {session_id}"}
        return session, None

    def _drop_connection_session(self) -> None:
        self.session_id = None
        self.session_token = None
        self._session = None
        self._kernel = None
        self._agent_manager = None
        self._intent_kernel = None

    def _kernel_for(self, session: Optional[UserSession]) -> Kernel:
        """Kernel bound to `session`, reusing this connection's when it is ours."""
        if session is not None and session is self._session:
            return self.kernel
        return make_kernel(session, **self._llm_kwargs())

    def data_received(self, data: bytes) -> None:
        self.buffer.extend(data)
        while b"\n" in self.buffer:
            line_bytes, self.buffer = self.buffer.split(b"\n", 1)
            line = line_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            asyncio.create_task(self._process(line))

    def connection_lost(self, exc: Optional[Exception]) -> None:
        self.transport = None

    async def _resolve_confirmation(self, request: ConfirmationRequest) -> str:
        """Send a confirmation_required frame and wait for the client's `confirm`."""
        fut: asyncio.Future = self.loop.create_future()
        self._pending_confirmations[request.node_id] = fut
        await self._send(
            {
                "ok": True,
                "type": "confirmation_required",
                "step_id": request.node_id,
                "description": request.description,
                "impact": request.impact,
                "options": list(request.options),
            }
        )
        try:
            return await asyncio.wait_for(fut, timeout=120.0)
        except asyncio.TimeoutError:
            return "skip"
        finally:
            self._pending_confirmations.pop(request.node_id, None)

    async def _process(self, line: str) -> None:
        """Parse one JSON line, handle the command, send response."""
        try:
            request = json.loads(line)
        except json.JSONDecodeError as e:
            await self._send({"ok": False, "error": f"Invalid JSON: {e}"})
            return

        cmd = request.get("cmd", "")

        if cmd == "ping":
            await self._send({"ok": True, "result": "pong"})
            return

        if cmd == "confirm":
            step_id = request.get("step_id", "")
            decision = str(request.get("decision", "")).lower()
            fut = self._pending_confirmations.get(step_id)
            if fut is None or fut.done():
                await self._send(
                    {"ok": False, "error": f"No pending confirmation for {step_id}"}
                )
                return
            fut.set_result(decision or "skip")
            await self._send({"ok": True, "result": "confirmation received"})
            return

        if cmd == "intent":
            text = request.get("text", "")
            if not text:
                await self._send({"ok": False, "error": "text is required"})
                return
            stream = bool(request.get("stream", False))
            try:
                if stream:
                    async for frame in self.intent_kernel.receive_streaming(
                        text,
                        context={"session_id": self.session_id},
                        resolver=self._resolve_confirmation,
                    ):
                        await self._send(frame)
                        # If we asked for confirmation, the `confirm` cmd will
                        # arrive on this same connection and resolve the future
                        # before the streaming generator produces the next frame.
                else:
                    response = await self.intent_kernel.receive(
                        text,
                        context={"session_id": self.session_id},
                        resolver=self._resolve_confirmation,
                    )
                    await self._send(response)
            except Exception as e:
                await self._send({"ok": False, "error": str(e)})
            return

        if cmd == "login":
            username = request.get("username", "").strip()
            if not username:
                await self._send({"ok": False, "error": "username is required"})
                return
            try:
                session = await self.session_manager.create_session(username)
                if self.session_id:
                    self._session_tokens.pop(self.session_id, None)
                token = secrets.token_urlsafe(32)
                self._session_tokens[session.session_id] = token
                self.session_id = session.session_id
                self.session_token = token
                self._session = session
                self._kernel = None
                self._agent_manager = None
                self._intent_kernel = None
                await self._send(
                    {
                        "ok": True,
                        "result": f"Logged in as {username} (session: {session.session_id})",
                        "session_id": session.session_id,
                        "username": session.username,
                        "session_token": token,
                    }
                )
            except Exception as e:
                await self._send({"ok": False, "error": str(e)})
            return

        if cmd == "logout":
            if request.get("session_id"):
                session, error = await self._resolve_session(request)
                if error:
                    await self._send(error)
                    return
                if session is None:
                    await self._send({"ok": False, "error": "Session not found"})
                    return
                await self.session_manager.destroy_session(session.session_id)
                self._session_tokens.pop(session.session_id, None)
                if session.session_id == self.session_id:
                    self._drop_connection_session()
                await self._send({"ok": True, "result": "Logged out."})
                return
            if self.session_id:
                await self.session_manager.destroy_session(self.session_id)
                self._session_tokens.pop(self.session_id, None)
            self._drop_connection_session()
            await self._send({"ok": True, "result": "Logged out."})
            return

        if cmd == "whoami":
            if self._session:
                await self._send(
                    {
                        "ok": True,
                        "result": (
                            f"User: {self._session.username}\n"
                            f"Session: {self._session.session_id}\n"
                            f"Requests: {self._session.request_count}\n"
                            f"Budget: {self._session.budget.spent}/{self._session.budget.max_tokens_per_session} tokens"
                        ),
                        "session_id": self.session_id,
                        "username": self._session.username,
                    }
                )
            else:
                await self._send(
                    {
                        "ok": True,
                        "result": "Guest (not logged in)",
                        "session_id": None,
                        "username": None,
                    }
                )
            return

        if cmd == "clear_history":
            if request.get("session_id"):
                session, error = await self._resolve_session(request)
                if error:
                    await self._send(error)
                    return
            else:
                session = self._session
            if session is not None:
                session.clear_history()
            await self._send({"ok": True, "result": "Conversation history cleared."})
            return

        if cmd == "session_status":
            session, error = await self._resolve_session(request)
            if error:
                await self._send(error)
                return
            await self._send({"ok": True, "result": session.to_dict()})
            return

        if cmd == "session_history":
            session, error = await self._resolve_session(request)
            if error:
                await self._send(error)
                return
            await self._send(
                {
                    "ok": True,
                    "result": {
                        "session_id": session.session_id,
                        "username": session.username,
                        "messages": list(session.history),
                    },
                }
            )
            return

        if cmd in ("session_stats", "admin_list_sessions"):
            stats = await self.session_manager.list_sessions()
            if cmd == "admin_list_sessions":
                await self._send({"ok": True, "result": {"sessions": stats}})
                return
            active = [s for s in stats if time.time() - s["last_active"] < 300]
            await self._send(
                {
                    "ok": True,
                    "result": (
                        f"Total sessions: {len(stats)}\n"
                        f"Active (5m): {len(active)}\n"
                        f"Sample: {stats[0]['username'] if stats else 'none'}"
                    ),
                    "sessions": stats,
                }
            )
            return

        if cmd == "tools_list":
            tools = [self._tool_schema(name) for name in sorted(self.kernel.tools)]
            await self._send({"ok": True, "result": {"tools": tools}})
            return

        if cmd == "tool_schema":
            tool_name = request.get("tool", "")
            if tool_name not in self.kernel.tools:
                await self._send({"ok": False, "error": f"Tool not found: {tool_name}"})
                return
            await self._send({"ok": True, "result": self._tool_schema(tool_name)})
            return

        if cmd == "ai":
            text = request.get("text", "")
            if not text:
                await self._send({"ok": False, "error": "text is required"})
                return

            session = self._session
            if request.get("session_id"):
                session, error = await self._resolve_session(request)
                if error:
                    await self._send(error)
                    return

            try:
                if session is not None:
                    session.ensure_kernel(self._kernel_for)
                    result = await session.run(text)
                else:
                    result = await self.kernel.process_input(text)
                await self._send({"ok": True, "result": result})
            except BudgetExceededError:
                await self._send(
                    {
                        "ok": False,
                        "error": "Session token budget exhausted. Login again to reset.",
                    }
                )
            except Exception as e:
                await self._send({"ok": False, "error": str(e)})
            return

        if cmd == "tool":
            tool_name = request.get("tool", "")
            method_name = request.get("method", "")
            tool_args = request.get("args", {})

            session = self._session
            if request.get("session_id"):
                session, error = await self._resolve_session(request)
                if error:
                    await self._send(error)
                    return

            if session is not None:
                permissions = session.permissions
                if not permissions.can_use(tool_name):
                    await self._send(
                        {
                            "ok": False,
                            "error": f"Permission denied for tool: {tool_name}",
                        }
                    )
                    return

            result = await self._execute_tool(
                tool_name, method_name, tool_args, session
            )
            if result.get("ok") is True:
                await self._send({"ok": True, "result": result.get("result")})
            else:
                await self._send(
                    {"ok": False, "error": result.get("error", "unknown error")}
                )
            return

        await self._send({"ok": False, "error": f"Unknown cmd: {cmd}"})

    async def _execute_tool(
        self,
        tool_name: str,
        method_name: str,
        tool_args: dict,
        session: Optional[UserSession] = None,
    ) -> dict:
        """Instantiate a registered service tool class and call the named method."""
        kernel = self.kernel if session is None else self._kernel_for(session)
        if tool_name not in kernel.tools:
            return {"ok": False, "error": f"Tool not found: {tool_name}"}

        try:
            tool_class = kernel.tools[tool_name]
            if not method_name:
                return {
                    "ok": False,
                    "error": f"No method specified for tool '{tool_name}'",
                }
            if not hasattr(tool_class, method_name):
                return {
                    "ok": False,
                    "error": f"Method '{method_name}' not found on {tool_name}",
                }

            instance = tool_class()
            if tool_name == "file" and session is not None:
                instance = SandboxedFileService(str(session.sandbox_path))
            method = getattr(instance, method_name)
            result = method(**tool_args)

            if inspect.iscoroutine(result):
                result = await result
            if is_dataclass(result):
                result = asdict(result)
            if isinstance(result, (dict, list)):
                result = json.dumps(result)
            return {"ok": True, "result": result}
        except TypeError as e:
            return {
                "ok": False,
                "error": f"Bad args for {tool_name}.{method_name}: {e}",
            }
        except Exception as e:
            return {"ok": False, "error": f"{tool_name}.{method_name} failed: {e}"}

    def _tool_schema(self, tool_name: str) -> dict:
        """Describe one registered tool: its public methods and their arguments."""
        kernel = self.kernel
        tool_class = kernel.tools[tool_name]
        methods: dict[str, dict] = {}
        for method_name, member in inspect.getmembers(
            tool_class, predicate=inspect.isfunction
        ):
            if method_name.startswith("_"):
                continue
            try:
                signature = inspect.signature(member)
            except (TypeError, ValueError):
                continue
            parameters: dict[str, dict] = {}
            for param_name, param in signature.parameters.items():
                if param_name == "self":
                    continue
                annotation = param.annotation
                if annotation is inspect.Parameter.empty:
                    type_name = "any"
                elif isinstance(annotation, str):
                    type_name = annotation
                else:
                    type_name = getattr(annotation, "__name__", str(annotation))
                parameters[param_name] = {
                    "type": type_name,
                    "required": param.default is inspect.Parameter.empty,
                }
            doc = inspect.getdoc(member) or ""
            methods[method_name] = {
                "description": doc.splitlines()[0] if doc else "",
                "parameters": parameters,
            }
        class_doc = inspect.getdoc(tool_class) or ""
        return {
            "name": tool_name,
            "description": class_doc.splitlines()[0] if class_doc else "",
            "methods": methods,
        }

    async def _send(self, payload: dict) -> None:
        if self.transport is None:
            return
        data = json.dumps(payload).encode("utf-8") + b"\n"
        self.transport.write(data)


class SocketServer:
    def __init__(
        self,
        unix_path: str | None = None,
        tcp_host: str = "127.0.0.1",
        tcp_port: int | None = None,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        # An explicit key wins; otherwise fall back to a provider env var.
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY") or None
        self.unix_path = unix_path or os.environ.get(
            "BANTU_SOCK_PATH", "/tmp/bantu.sock"
        )
        self.tcp_host = tcp_host
        env_tcp_port = os.environ.get("BANTU_TCP_PORT")
        if env_tcp_port is not None:
            self.tcp_port = int(env_tcp_port)
        elif tcp_port is None:
            self.tcp_port = 18792
        else:
            self.tcp_port = tcp_port
        self.bound_tcp_port: Optional[int] = None
        self._session_manager: Optional[SessionManager] = None
        # session_id -> access token, shared by every client connection
        self._session_tokens: dict[str, str] = {}
        self._kernel: Optional[Kernel] = None
        self._unix_server: Optional[asyncio.Server] = None
        self._tcp_server: Optional[asyncio.Server] = None
        self._shutdown_event = asyncio.Event()
        self._started_event = asyncio.Event()

    @property
    def session_manager(self) -> SessionManager:
        if self._session_manager is None:
            self._session_manager = SessionManager()
        return self._session_manager

    async def _make_protocol_factory(self):
        loop = asyncio.get_running_loop()

        def factory() -> ShellProtocol:
            return ShellProtocol(
                self.session_manager,
                loop,
                self._session_tokens,
                provider=self.provider,
                model=self.model,
                api_key=self.api_key,
            )

        return factory

    async def _run_unix_server(self) -> None:
        if os.path.exists(self.unix_path):
            os.unlink(self.unix_path)

        loop = asyncio.get_running_loop()
        factory = await self._make_protocol_factory()

        self._unix_server = await loop.create_unix_server(
            factory,
            path=self.unix_path,
        )
        os.chmod(self.unix_path, 0o600)
        print(f"Unix socket listening on {self.unix_path}", flush=True)

    async def _run_tcp_server(self) -> None:
        loop = asyncio.get_running_loop()
        factory = await self._make_protocol_factory()

        self._tcp_server = await loop.create_server(
            factory,
            host=self.tcp_host,
            port=self.tcp_port,
        )
        self.bound_tcp_port = None
        for sock in self._tcp_server.sockets or []:
            if sock.family == socket.AF_INET:
                actual = sock.getsockname()
                self.bound_tcp_port = int(actual[1])
                print(f"TCP socket listening on {actual[0]}:{actual[1]}", flush=True)
                break

    async def run(self) -> None:
        loop = asyncio.get_running_loop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(
                sig, lambda s=sig: asyncio.create_task(self.shutdown(s))
            )

        await self._run_unix_server()
        await self._run_tcp_server()

        print("Shell bridge ready.", flush=True)
        self._started_event.set()

        await self._shutdown_event.wait()

    async def shutdown(self, sig: Optional[signal.Signals] = None) -> None:
        if sig is not None:
            name = sig.name if hasattr(sig, "name") else str(sig)
            print(f"\nShutdown requested ({name})…", flush=True)
        else:
            print("\nShutting down…", flush=True)

        self._shutdown_event.set()

        if self._unix_server:
            self._unix_server.close()
            await self._unix_server.wait_closed()
            self._unix_server = None
        if self._tcp_server:
            self._tcp_server.close()
            await self._tcp_server.wait_closed()
            self._tcp_server = None

        if os.path.exists(self.unix_path):
            try:
                os.unlink(self.unix_path)
            except FileNotFoundError:
                pass

        print("Shell bridge stopped.", flush=True)


def parse_cli_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    """Parse the socket server's command-line options."""
    parser = argparse.ArgumentParser(description="Bantu-OS socket server")
    parser.add_argument(
        "--socket",
        default=None,
        help="Unix socket path (default: $BANTU_SOCK_PATH or /tmp/bantu.sock)",
    )
    parser.add_argument(
        "--provider",
        default=None,
        help="LLM provider: openrouter or openai (default: openrouter)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name for the provider (default: from settings)",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Provider API key (default: $OPENROUTER_API_KEY or settings)",
    )
    return parser.parse_args(argv)


async def main(argv: Optional[list[str]] = None) -> None:
    args = parse_cli_args(argv)
    server = SocketServer(
        unix_path=args.socket,
        provider=args.provider,
        model=args.model,
        api_key=args.api_key,
    )
    try:
        await server.run()
    except KeyboardInterrupt:
        await server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
