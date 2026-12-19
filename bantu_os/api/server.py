"""Bantu-OS Network API Server — Phase 3

HTTP API with API key auth, rate limiting, and full kernel/session integration.
Serves external clients (web, mobile) over HTTP while the kernel remains Unix-socket-only.

Endpoints:
  GET  /health                          — health check
  POST /api/auth/verify                 — verify API key
  POST /api/auth/key                    — create API key
  POST /api/ai/chat                    — send a chat message
  GET  /api/sessions                    — list sessions
  POST /api/sessions                   — create session
  GET  /api/sessions/:id               — get session info
  DELETE /api/sessions/:id            — destroy session
  GET  /api/sessions/:id/history       — get conversation history
  DELETE /api/sessions/:id/history     — clear session history
  POST /api/sessions/:id/tools/:tool   — call a tool
  GET  /api/tools                       — list available tools
  GET  /api/tools/:name                 — get tool schema

Auth: Authorization: Bearer <api_key> header on all /api/* routes.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
from typing import Any

from aiohttp import web

from .api_key_store import APIKeyStore
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

# ─── Kernel bridge ────────────────────────────────────────────────────────────

SOCKET_PATH = "/tmp/bantu.sock"


def _socket_path() -> str:
    """Kernel socket path; BANTU_SOCK_PATH overrides the default."""
    return os.environ.get("BANTU_SOCK_PATH") or SOCKET_PATH


async def _socket_request(payload: dict, timeout: float = 30.0) -> dict:
    """Send one JSON request to the kernel socket and return the parsed reply.

    The API talks only to the kernel socket. The admin socket belongs to the
    service manager and speaks a different protocol, so there is no fallback:
    when the kernel socket is unavailable the caller gets an explicit error.
    """
    sock_path = _socket_path()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(sock_path), timeout=5.0
        )
    except Exception as e:  # noqa: BLE001 - boundary catch
        return {"ok": False, "error": f"Kernel socket unavailable: {e}"}

    try:
        writer.write((json.dumps(payload) + "\n").encode())
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    except TimeoutError:
        return {"ok": False, "error": "Kernel request timed out"}
    except Exception as e:  # noqa: BLE001 - boundary catch
        return {"ok": False, "error": f"Kernel request failed: {e}"}
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (  # noqa: S110 - boundary catch
            Exception  # noqa: BLE001 - boundary catch
        ):
            pass

    if not line:
        return {"ok": False, "error": "Kernel closed the connection"}
    try:
        return json.loads(line.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"Invalid response from kernel: {e}"}


# ─── Auth middleware ───────────────────────────────────────────────────────────

_api_key_store: APIKeyStore | None = None


@web.middleware
async def auth_middleware(request: web.Request, handler) -> web.Response:
    """Require valid API key on all /api/* routes."""

    if not request.path.startswith("/api/"):
        return await handler(request)

    if request.path == "/api/auth/verify":
        return await handler(request)

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return _json_error(401, "Missing or invalid Authorization header")

    key = auth_header[7:]
    if request.path == "/api/auth/key":
        admin_key = os.getenv("BANTU_ADMIN_API_KEY", "")
        if not admin_key or not hmac.compare_digest(key, admin_key):
            return _json_error(401, "Admin API key required")
    elif _api_key_store is None or not await _api_key_store.verify(key):
        return _json_error(401, "Invalid API key")

    rate_limiter: RateLimiter = request.app["rate_limiter"]
    if not await rate_limiter.check(key):
        return _json_error(429, "Rate limit exceeded")

    request["api_key"] = key
    request["key_info"] = (
        await _api_key_store.get_key_info(key) if _api_key_store else {}
    )

    return await handler(request)


# ─── Response helpers ──────────────────────────────────────────────────────────


def _json(data: Any, status: int = 200) -> web.Response:
    return web.Response(
        text=json.dumps(data, ensure_ascii=False),
        status=status,
        content_type="application/json",
    )


def _json_error(status: int, message: str) -> web.Response:
    return web.Response(
        text=json.dumps({"error": message}, ensure_ascii=False),
        status=status,
        content_type="application/json",
    )


# ─── Session ownership ─────────────────────────────────────────────────────────
#
# A session belongs to the API key that created it. The kernel issues a
# per-session token at login; the API keeps that token server-side next to the
# owning key_id, so a caller can only reach sessions its own key created (an
# "admin" tier key may reach any session).


def _caller_key_id(request: web.Request) -> str:
    return str(request.get("key_info", {}).get("key_id") or "")


def _caller_is_admin(request: web.Request) -> bool:
    return request.get("key_info", {}).get("tier") == "admin"


def _authorize_session(
    request: web.Request, session_id: str
) -> tuple[str | None, web.Response | None]:
    """Return (session_token, None) when the caller may act on the session."""
    record = request.app["sessions"].get(session_id)
    if record is None:
        return None, _json_error(404, "Session not found")
    if record["key_id"] != _caller_key_id(request) and not _caller_is_admin(request):
        return None, _json_error(403, "Session belongs to another API key")
    return record["token"], None


# ─── Routes ───────────────────────────────────────────────────────────────────


async def health(request: web.Request) -> web.Response:
    """GET /health — lightweight health check."""
    return _json({"status": "ok", "service": "bantu-os-api", "version": "0.1.0"})


async def auth_verify(request: web.Request) -> web.Response:
    """POST /api/auth/verify — verify an API key."""
    body = await request.json()
    key = body.get("api_key", "")
    if not key:
        return _json_error(400, "api_key required")
    if _api_key_store is None or not await _api_key_store.verify(key):
        return _json_error(401, "Invalid API key")
    info = await _api_key_store.get_key_info(key)
    return _json(
        {"ok": True, "key_id": info.get("key_id"), "tier": info.get("tier", "free")}
    )


async def auth_create_key(request: web.Request) -> web.Response:
    """POST /api/auth/key — create a new API key for an authenticated caller."""
    body = await request.json()
    tier = body.get("tier", "free")
    label = body.get("label", "")
    if _api_key_store is None:
        return _json_error(500, "API key store not initialized")
    key, info = await _api_key_store.create_key(tier=tier, label=label)
    return _json(
        {"api_key": key, "key_id": info["key_id"], "tier": info["tier"]}, status=201
    )


async def ai_chat(request: web.Request) -> web.Response:
    """POST /api/ai/chat — send a message to the AI."""
    body = await request.json()
    text = body.get("text", "")
    session_id = body.get("session_id")
    system_prompt = body.get("system_prompt")
    temperature = float(body.get("temperature", 0.7))

    if not text:
        return _json_error(400, "'text' field required")

    session_token = None
    if session_id:
        session_token, error = _authorize_session(request, session_id)
        if error is not None:
            return error

    kernel_req: dict[str, Any] = {"cmd": "ai", "text": text}
    if session_id:
        kernel_req["session_id"] = session_id
        kernel_req["session_token"] = session_token
    if system_prompt:
        kernel_req["system_prompt"] = system_prompt
    if temperature != 0.7:
        kernel_req["temperature"] = temperature

    response = await _socket_request(kernel_req)

    if response.get("ok"):
        result = response.get("result", "")
        out: dict[str, Any] = {"response": result}
        if session_id:
            out["session_id"] = session_id
        elif response.get("session_id"):
            out["session_id"] = response["session_id"]
        return _json(out)
    return _json_error(500, response.get("error", "AI request failed"))


async def session_list(request: web.Request) -> web.Response:
    """GET /api/sessions — list sessions the caller's key may see."""
    result = await _socket_request({"cmd": "admin_list_sessions"}, timeout=10.0)
    if not result.get("ok"):
        return _json_error(500, result.get("error", "Failed to list sessions"))
    sessions = result.get("result", {}).get("sessions", [])
    if not _caller_is_admin(request):
        key_id = _caller_key_id(request)
        owned = request.app["sessions"]
        sessions = [
            s
            for s in sessions
            if owned.get(s.get("session_id"), {}).get("key_id") == key_id
        ]
    return _json({"sessions": sessions})


async def session_create(request: web.Request) -> web.Response:
    """POST /api/sessions — create a new session."""
    body = await request.json()
    username = body.get("username", f"user_{secrets.token_hex(4)}")
    result = await _socket_request({"cmd": "login", "username": username}, timeout=10.0)
    if not result.get("ok"):
        return _json_error(500, result.get("error", "Failed to create session"))

    session_id = result.get("session_id")
    session_token = result.get("session_token")
    if not session_id or not session_token:
        return _json_error(500, "Kernel did not return a session token")

    existing = request.app["sessions"].get(session_id)
    if existing is not None and existing["key_id"] != _caller_key_id(request):
        return _json_error(409, "Session is owned by another API key")

    request.app["sessions"][session_id] = {
        "key_id": _caller_key_id(request),
        "token": session_token,
    }
    return _json(
        {
            "ok": True,
            "session_id": session_id,
            "username": result.get("username", username),
        },
        status=201,
    )


async def session_get(request: web.Request) -> web.Response:
    """GET /api/sessions/:id — get session info."""
    session_id = request.match_info["id"]
    session_token, error = _authorize_session(request, session_id)
    if error is not None:
        return error
    result = await _socket_request(
        {
            "cmd": "session_status",
            "session_id": session_id,
            "session_token": session_token,
        },
        timeout=10.0,
    )
    if result.get("ok"):
        return _json(result.get("result", {}))
    message = result.get("error", "Session not found")
    if message.startswith("Session not found"):
        return _json_error(404, message)
    return _json_error(500, message)


async def session_delete(request: web.Request) -> web.Response:
    """DELETE /api/sessions/:id — destroy session."""
    session_id = request.match_info["id"]
    session_token, error = _authorize_session(request, session_id)
    if error is not None:
        return error
    result = await _socket_request(
        {"cmd": "logout", "session_id": session_id, "session_token": session_token},
        timeout=10.0,
    )
    if result.get("ok"):
        request.app["sessions"].pop(session_id, None)
        return _json({"ok": True})
    return _json_error(500, result.get("error", "Failed to destroy session"))


async def session_history(request: web.Request) -> web.Response:
    """GET/DELETE /api/sessions/:id/history."""
    session_id = request.match_info["id"]
    session_token, error = _authorize_session(request, session_id)
    if error is not None:
        return error
    cmd = "clear_history" if request.method == "DELETE" else "session_history"
    result = await _socket_request(
        {"cmd": cmd, "session_id": session_id, "session_token": session_token},
        timeout=10.0,
    )
    if result.get("ok"):
        return _json(result.get("result", {}))
    message = result.get("error", "Failed to access history")
    if message.startswith("Session not found"):
        return _json_error(404, message)
    return _json_error(500, message)


async def session_tool(request: web.Request) -> web.Response:
    """POST /api/sessions/:id/tools/:tool — call a tool in a session context."""
    session_id = request.match_info["id"]
    tool_name = request.match_info["tool"]
    session_token, error = _authorize_session(request, session_id)
    if error is not None:
        return error
    body = await request.json()
    req = {
        "cmd": "tool",
        "session_id": session_id,
        "session_token": session_token,
        "tool": tool_name,
        "method": body.get("method", ""),
        "args": body.get("args", {}),
    }
    result = await _socket_request(req, timeout=30.0)
    if result.get("ok"):
        return _json({"ok": True, "result": result.get("result")})
    return _json_error(500, result.get("error", f"Tool '{tool_name}' failed"))


async def tools_list(request: web.Request) -> web.Response:
    """GET /api/tools — list all available tools and their schemas."""
    result = await _socket_request({"cmd": "tools_list"}, timeout=10.0)
    if result.get("ok"):
        return _json({"tools": result.get("result", {}).get("tools", [])})
    return _json_error(500, result.get("error", "Failed to list tools"))


async def tool_schema(request: web.Request) -> web.Response:
    """GET /api/tools/:name — get schema for a specific tool."""
    tool_name = request.match_info["name"]
    result = await _socket_request(
        {"cmd": "tool_schema", "tool": tool_name}, timeout=10.0
    )
    if result.get("ok"):
        return _json(result.get("result", {}))
    return _json_error(404, result.get("error", f"Tool '{tool_name}' not found"))


async def cors_preflight(request: web.Request) -> web.Response:
    """Handle CORS preflight requests."""
    origin = request.headers.get("Origin", "*")
    resp = web.Response()
    resp.headers["Access-Control-Allow-Origin"] = origin
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


# ─── App setup ───────────────────────────────────────────────────────────────


def create_app(
    api_key_store: APIKeyStore | None = None,
    rate_limiter: RateLimiter | None = None,
) -> web.Application:
    """Build and configure the aiohttp application."""
    global _api_key_store
    if api_key_store is not None:
        _api_key_store = api_key_store

    app = web.Application(middlewares=[auth_middleware])
    app["rate_limiter"] = rate_limiter or RateLimiter()
    app["api_key_store"] = api_key_store or APIKeyStore()
    # session_id -> {"key_id": owner, "token": kernel session token}
    app["sessions"] = {}

    if api_key_store is not None:
        _api_key_store = api_key_store

    # Routes
    app.router.add_get("/health", health)
    app.router.add_post("/api/auth/verify", auth_verify)
    app.router.add_post("/api/auth/key", auth_create_key)
    app.router.add_post("/api/ai/chat", ai_chat)

    app.router.add_get("/api/sessions", session_list)
    app.router.add_post("/api/sessions", session_create)
    app.router.add_get(r"/api/sessions/{id}", session_get)
    app.router.add_delete(r"/api/sessions/{id}", session_delete)
    app.router.add_get(r"/api/sessions/{id}/history", session_history)
    app.router.add_delete(r"/api/sessions/{id}/history", session_history)
    app.router.add_post(r"/api/sessions/{id}/tools/{tool}", session_tool)

    app.router.add_get("/api/tools", tools_list)
    app.router.add_get(r"/api/tools/{name}", tool_schema)

    # CORS
    app.router.add_options("/api/{tail:.+}", cors_preflight)
    app.router.add_options("/health", cors_preflight)

    return app


# ─── CLI entry point ─────────────────────────────────────────────────────────


def main() -> None:
    """Run the API server."""
    import argparse

    parser = argparse.ArgumentParser(description="Bantu-OS Network API Server")
    parser.add_argument("--port", type=int, default=8080, help="Port to listen on")
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind to")
    parser.add_argument("--api-keys-path", default="/etc/bantu/api_keys.json")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="[api] %(message)s")

    key_store = APIKeyStore(storage_path=args.api_keys_path)
    limiter = RateLimiter()
    app = create_app(api_key_store=key_store, rate_limiter=limiter)

    logger.info("Starting Bantu-OS Network API on %s:%s", args.host, args.port)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
