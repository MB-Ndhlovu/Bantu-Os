"""
Integration tests: HTTP API (bantu_os.api.server) over a real kernel socket.

A real SocketServer listens on a temporary Unix socket and the aiohttp app
talks to it through ``BANTU_SOCK_PATH``. No protocol mocks on the API side.

Covered:
- login (POST /api/sessions) hands back a session id the kernel knows
- session status (GET /api/sessions/:id)
- chat in a session, then history read and clear
- tool listing and per-tool schema
- sessions are bound to the API key that created them; another key is
  refused, and the socket server refuses tokenless session access too
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bantu_os.api.api_key_store import APIKeyStore
from bantu_os.api.rate_limiter import RateLimiter
from bantu_os.api.server import create_app
from bantu_os.core import socket_server as socket_server_module
from bantu_os.core.socket_server import SocketServer


async def _send_line(payload: dict, socket_path: str) -> dict:
    """Talk to the kernel socket directly, as the shell would."""
    reader, writer = await asyncio.open_unix_connection(socket_path)
    try:
        writer.write(json.dumps(payload).encode("utf-8") + b"\n")
        await writer.drain()
        line = await reader.readline()
        return json.loads(line.decode("utf-8"))
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


@pytest.fixture
async def kernel_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Start a real SocketServer on a temporary socket and point the API at it."""
    socket_path = str(tmp_path / "bantu.sock")
    monkeypatch.setenv("BANTU_SOCK_PATH", socket_path)

    # Replace only the LLM call: tool registration and the socket stay real.
    real_make_kernel = socket_server_module.make_kernel

    async def fake_process_input(self, text, **kwargs):
        return f"echo: {text}"

    def fake_make_kernel(session=None):
        kernel = real_make_kernel(session)
        kernel.process_input = fake_process_input.__get__(kernel)
        return kernel

    monkeypatch.setattr(socket_server_module, "make_kernel", fake_make_kernel)

    server = SocketServer(unix_path=socket_path, tcp_port=0)
    task = asyncio.create_task(server.run())
    try:
        for _ in range(100):
            if os.path.exists(socket_path):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("kernel socket server did not start")
        yield socket_path
    finally:
        await server.shutdown()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.fixture
async def api(api_keys, kernel_socket):
    """HTTP API client backed by a real key store, talking to the kernel socket."""
    store = APIKeyStore(api_keys)
    primary, _ = await store.create_key(tier="free", label="primary")
    other, _ = await store.create_key(tier="free", label="other")
    client = TestClient(
        TestServer(create_app(api_key_store=store, rate_limiter=RateLimiter()))
    )
    await client.start_server()
    try:
        yield client, primary, other
    finally:
        await client.close()


@pytest.fixture
def api_keys(tmp_path: Path) -> Path:
    return tmp_path / "api_keys.json"


def _auth(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


@pytest.mark.asyncio
async def test_login_status_chat_history_and_clear(api, kernel_socket):
    client, key, _ = api
    username = f"alice_{secrets.token_hex(3)}"

    # login
    response = await client.post(
        "/api/sessions", json={"username": username}, headers=_auth(key)
    )
    assert response.status == 201
    created = await response.json()
    session_id = created["session_id"]
    assert created["username"] == username
    assert session_id

    # status
    response = await client.get(f"/api/sessions/{session_id}", headers=_auth(key))
    assert response.status == 200
    status = await response.json()
    assert status["session_id"] == session_id
    assert status["username"] == username
    assert status["request_count"] == 0

    # chat inside the session, then read the history
    response = await client.post(
        "/api/ai/chat",
        json={"text": "hello kernel", "session_id": session_id},
        headers=_auth(key),
    )
    assert response.status == 200
    chat = await response.json()
    assert chat["response"] == "echo: hello kernel"
    assert chat["session_id"] == session_id

    response = await client.get(
        f"/api/sessions/{session_id}/history", headers=_auth(key)
    )
    assert response.status == 200
    history = await response.json()
    assert history["session_id"] == session_id
    assert {"role": "user", "content": "hello kernel"} in history["messages"]
    assert {"role": "assistant", "content": "echo: hello kernel"} in history["messages"]

    # clear history
    response = await client.delete(
        f"/api/sessions/{session_id}/history", headers=_auth(key)
    )
    assert response.status == 200
    response = await client.get(
        f"/api/sessions/{session_id}/history", headers=_auth(key)
    )
    assert (await response.json())["messages"] == []


@pytest.mark.asyncio
async def test_tools_list_and_schema(api):
    client, key, _ = api

    response = await client.get("/api/tools", headers=_auth(key))
    assert response.status == 200
    tools = (await response.json())["tools"]
    names = {tool["name"] for tool in tools}
    assert {"file", "process", "network"} <= names

    response = await client.get("/api/tools/file", headers=_auth(key))
    assert response.status == 200
    schema = await response.json()
    assert schema["name"] == "file"
    assert "read" in schema["methods"]
    assert "path" in schema["methods"]["read"]["parameters"]

    response = await client.get("/api/tools/no_such_tool", headers=_auth(key))
    assert response.status == 404


@pytest.mark.asyncio
async def test_session_is_scoped_to_its_api_key(api, kernel_socket):
    client, key, other_key = api
    username = f"bob_{secrets.token_hex(3)}"

    response = await client.post(
        "/api/sessions", json={"username": username}, headers=_auth(key)
    )
    session_id = (await response.json())["session_id"]

    # another API key cannot read, clear or destroy it
    assert (
        await client.get(f"/api/sessions/{session_id}", headers=_auth(other_key))
    ).status == 403
    assert (
        await client.get(
            f"/api/sessions/{session_id}/history", headers=_auth(other_key)
        )
    ).status == 403
    assert (
        await client.delete(
            f"/api/sessions/{session_id}/history", headers=_auth(other_key)
        )
    ).status == 403
    assert (
        await client.delete(f"/api/sessions/{session_id}", headers=_auth(other_key))
    ).status == 403

    # the owner's session is untouched
    response = await client.get(f"/api/sessions/{session_id}", headers=_auth(key))
    assert response.status == 200

    # the socket server itself refuses session access without the token
    direct = await _send_line(
        {"cmd": "session_status", "session_id": session_id}, kernel_socket
    )
    assert direct["ok"] is False
    assert "Session not found" in direct["error"]
    direct = await _send_line(
        {"cmd": "session_history", "session_id": session_id, "session_token": "guess"},
        kernel_socket,
    )
    assert direct["ok"] is False

    # unknown ids look the same from the API
    response = await client.get("/api/sessions/sess_nobody_1", headers=_auth(key))
    assert response.status == 404


@pytest.mark.asyncio
async def test_delete_session_removes_it(api):
    client, key, _ = api
    username = f"carol_{secrets.token_hex(3)}"
    response = await client.post(
        "/api/sessions", json={"username": username}, headers=_auth(key)
    )
    session_id = (await response.json())["session_id"]

    response = await client.delete(f"/api/sessions/{session_id}", headers=_auth(key))
    assert response.status == 200
    assert (await response.json())["ok"] is True

    response = await client.get(f"/api/sessions/{session_id}", headers=_auth(key))
    assert response.status == 404


@pytest.mark.asyncio
async def test_session_list_only_shows_own_sessions(api):
    client, key, other_key = api
    own_user = f"dave_{secrets.token_hex(3)}"
    other_user = f"erin_{secrets.token_hex(3)}"

    own_id = (
        await (
            await client.post(
                "/api/sessions", json={"username": own_user}, headers=_auth(key)
            )
        ).json()
    )["session_id"]
    other_id = (
        await (
            await client.post(
                "/api/sessions", json={"username": other_user}, headers=_auth(other_key)
            )
        ).json()
    )["session_id"]

    response = await client.get("/api/sessions", headers=_auth(key))
    assert response.status == 200
    listed = {s["session_id"] for s in (await response.json())["sessions"]}
    assert own_id in listed
    assert other_id not in listed
