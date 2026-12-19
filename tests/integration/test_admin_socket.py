"""Integration tests: admin CLI <-> service manager over a real Unix socket.

The real admin protocol (``service_manager.create_admin_server`` +
``AdminProtocol``) is bound to a temporary socket, driven by the real CLI
client code (``bantu_os.interface.cli.admin.send_command``), and backed by a
real ``Supervisor`` that spawns and stops a real child process. No protocol
mocks.

Covered:
- the admin socket is created owner-only (0600)
- ``status`` returns the shape the CLI prints (``result["services"]``)
- ``start`` / ``stop`` / ``restart`` change real process state and report a
  ``message`` the CLI can print
- ``logs`` returns the trailing TAIL_LINES lines of the service log
- bad requests (unknown service, missing service, unknown verb) fail cleanly
- ``ping`` and ``shutdown``
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

from bantu_os.interface.cli import admin as admin_cli
from bantu_os.services import service_manager
from bantu_os.services import supervisor as supervisor_module
from bantu_os.services.supervisor import ServiceDefinition, Supervisor


def _raw_request_sync(sock_path: str, line: str) -> dict:
    """Send one raw line to the admin socket and return the JSON reply."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5.0)
        sock.connect(sock_path)
        sock.sendall(line.encode("utf-8") + b"\n")
        sock.shutdown(socket.SHUT_WR)
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return json.loads(data.decode("utf-8"))
    finally:
        sock.close()


async def _cli(cmd: str, service: str | None = None) -> dict:
    """Run the CLI client off the event loop so the server can answer."""
    return await asyncio.to_thread(admin_cli.send_command, cmd, service)


async def _raw_request(sock_path: str, line: str) -> dict:
    """Send a raw protocol line off the event loop so the server can answer."""
    return await asyncio.to_thread(_raw_request_sync, sock_path, line)


@pytest.fixture
async def admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sock_path = str(tmp_path / "bantu-admin.sock")

    # Keep supervisor run/log dirs inside tmp_path (no /var writes).
    monkeypatch.setattr(supervisor_module, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(supervisor_module, "LOG_DIR", tmp_path / "log")

    # Point both sides at the temporary socket.
    monkeypatch.setattr(service_manager, "ADMIN_SOCK_PATH", sock_path)
    monkeypatch.setattr(admin_cli, "SOCK_PATH", sock_path)

    log_file = tmp_path / "kernel.log"
    log_file.write_text("".join(f"line {i}\n" for i in range(150)), encoding="utf-8")

    supervisor = Supervisor()
    supervisor.services["kernel"] = ServiceDefinition(
        name="kernel",
        command=[sys.executable, "-c", "import time; time.sleep(60)"],
        env={},
        pid_file=tmp_path / "kernel.pid",
        log_file=log_file,
    )

    server = await service_manager.create_admin_server(supervisor, sock_path)
    try:
        yield sock_path, supervisor, log_file
    finally:
        server.close()
        await server.wait_closed()
        await supervisor.stop_service("kernel")
        if os.path.exists(sock_path):
            os.unlink(sock_path)


async def test_admin_socket_is_owner_only(admin):
    sock_path, _, _ = admin
    mode = stat.S_IMODE(os.stat(sock_path).st_mode)
    assert mode == 0o600


async def test_status_matches_what_the_cli_prints(admin, capsys):
    _, _, log_file = admin

    resp = await _cli("status")
    assert resp["ok"] is True
    services = resp["result"]["services"]
    assert "kernel" in services
    kernel = services["kernel"]
    assert kernel["running"] is False
    assert kernel["pid"] is None
    assert kernel["log"] == str(log_file)
    assert kernel["socket"] is None

    # The CLI renders that exact shape without raising.
    admin_cli.print_status(services)
    out = capsys.readouterr().out
    assert "kernel" in out
    assert "no" in out


async def test_start_stop_restart_over_the_cli(admin):
    _, _, _ = admin

    resp = await _cli("start", "kernel")
    assert resp["ok"] is True
    assert resp["result"]["message"] == "kernel started"
    assert resp["result"]["status"] == "running"
    assert resp["result"]["service"] == "kernel"

    status = (await _cli("status"))["result"]["services"]["kernel"]
    assert status["running"] is True
    pid = status["pid"]
    assert isinstance(pid, int)
    os.kill(pid, 0)  # child process is really alive

    resp = await _cli("stop", "kernel")
    assert resp["ok"] is True
    assert resp["result"]["message"] == "kernel stopped"
    assert resp["result"]["status"] == "stopped"

    status = (await _cli("status"))["result"]["services"]["kernel"]
    assert status["running"] is False
    assert status["pid"] is None

    resp = await _cli("restart", "kernel")
    assert resp["ok"] is True
    assert resp["result"]["message"] == "kernel restarted"
    assert resp["result"]["status"] == "running"
    assert (await _cli("status"))["result"]["services"]["kernel"]["running"] is True

    assert (await _cli("stop", "kernel"))["ok"] is True


async def test_logs_returns_the_tail(admin):
    resp = await _cli("logs", "kernel")
    assert resp["ok"] is True
    result = resp["result"]
    assert result["service"] == "kernel"
    assert result["count"] == service_manager.TAIL_LINES
    assert len(result["lines"]) == service_manager.TAIL_LINES
    assert result["lines"][-1] == "line 149"
    assert result["lines"][0] == "line 50"


async def test_errors_are_reported_cleanly(admin):
    sock_path, _, _ = admin

    resp = await _cli("start", "nosuchservice")
    assert resp["ok"] is False
    assert "unknown service" in resp["error"]

    resp = await _cli("logs", "nosuchservice")
    assert resp["ok"] is False
    assert "unknown service" in resp["error"]

    # missing service name
    resp = await _raw_request(sock_path, '{"cmd": "stop"}')
    assert resp["ok"] is False
    assert "service name required" in resp["error"]

    # unknown verb
    resp = await _raw_request(sock_path, '{"cmd": "frobnicate"}')
    assert resp["ok"] is False
    assert "Unknown cmd" in resp["error"]

    # malformed JSON
    resp = await _raw_request(sock_path, "{not json")
    assert resp["ok"] is False
    assert "Invalid JSON" in resp["error"]

    # legacy clients that still send "arg" keep working
    resp = await _raw_request(sock_path, '{"cmd": "logs", "arg": "kernel"}')
    assert resp["ok"] is True
    assert resp["result"]["count"] == service_manager.TAIL_LINES


async def test_ping_and_shutdown(admin):
    _, supervisor, _ = admin

    resp = await _cli("ping")
    assert resp["ok"] is True
    assert resp["result"] == "pong"

    resp = await _cli("shutdown")
    assert resp["ok"] is True
    assert resp["result"]["message"] == "shutting down"
    assert supervisor._shutdown_requested is True
