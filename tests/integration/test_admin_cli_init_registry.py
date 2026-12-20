"""Integration tests: admin CLI daemon services register with the C init registry.

A real Supervisor (starting real child processes) is driven through the real
admin socket protocol by the real CLI client. A fake init registry socket
speaking the JSON-line protocol of init/registry_socket.c stands in for the C
init.

Covered:
- a service started through the admin CLI registers with its real PID
- it heartbeats while running
- stopping it unregisters it and stops the heartbeats
- a missing registry socket is tolerated (start/stop still work)
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from bantu_os.interface.cli import admin as admin_cli
from bantu_os.services import service_manager
from bantu_os.services import supervisor as supervisor_module
from bantu_os.services.supervisor import ServiceDefinition, Supervisor


class FakeInitRegistry:
    """Minimal Unix socket server speaking the init registry protocol."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(path))
        self._server.listen(8)
        self._server.settimeout(0.1)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                data = conn.recv(4096).decode("utf-8", errors="replace")
                for line in data.splitlines():
                    if not line.strip():
                        continue
                    payload = json.loads(line)
                    with self._lock:
                        self.requests.append(payload)
                    response = {"ok": True, "message": payload.get("cmd")}
                    conn.sendall((json.dumps(response) + "\n").encode())

    def by_cmd(self, cmd: str) -> list[dict]:
        with self._lock:
            return [r for r in self.requests if r.get("cmd") == cmd]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._server.close()
        self.path.unlink(missing_ok=True)


async def _cli(cmd: str, service: str | None = None) -> dict:
    """Run the CLI client off the event loop so the server can answer."""
    return await asyncio.to_thread(admin_cli.send_command, cmd, service)


async def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


async def _make_admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry):
    sock_path = str(tmp_path / "bantu-admin.sock")
    monkeypatch.setattr(supervisor_module, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(supervisor_module, "LOG_DIR", tmp_path / "log")
    monkeypatch.setattr(service_manager, "ADMIN_SOCK_PATH", sock_path)
    monkeypatch.setattr(admin_cli, "SOCK_PATH", sock_path)
    monkeypatch.setenv(
        "BANTU_INIT_REGISTRY_SOCKET",
        str(registry.path) if registry is not None else str(tmp_path / "absent.sock"),
    )

    supervisor = Supervisor(heartbeat_interval=0.05)
    supervisor.services["kernel"] = ServiceDefinition(
        name="kernel",
        command=[sys.executable, "-c", "import time; time.sleep(60)"],
        env={},
        pid_file=tmp_path / "kernel.pid",
        log_file=tmp_path / "kernel.log",
    )
    server = await service_manager.create_admin_server(supervisor, sock_path)
    return sock_path, supervisor, server


async def test_daemon_service_registers_heartbeats_and_unregisters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = FakeInitRegistry(tmp_path / "init.sock")
    sock_path, supervisor, server = await _make_admin(tmp_path, monkeypatch, registry)
    try:
        resp = await _cli("start", "kernel")
        assert resp["ok"] is True

        status = (await _cli("status"))["result"]["services"]["kernel"]
        pid = status["pid"]
        assert isinstance(pid, int)

        register = registry.by_cmd("register")
        assert len(register) == 1
        assert register[0]["name"] == "kernel"
        assert register[0]["pid"] == pid

        assert await _wait_for(
            lambda: len(registry.by_cmd("heartbeat")) >= 2
        ), "expected at least two heartbeats while running"
        heartbeat = registry.by_cmd("heartbeat")[0]
        assert heartbeat["name"] == "kernel"
        assert heartbeat["pid"] == pid

        resp = await _cli("stop", "kernel")
        assert resp["ok"] is True

        unregister = registry.by_cmd("unregister")
        assert len(unregister) == 1
        assert unregister[0]["name"] == "kernel"

        heartbeats_after_stop = len(registry.by_cmd("heartbeat"))
        await asyncio.sleep(0.2)
        assert len(registry.by_cmd("heartbeat")) == heartbeats_after_stop
    finally:
        server.close()
        await server.wait_closed()
        await supervisor.stop_service("kernel")
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        registry.close()


async def test_missing_registry_socket_is_tolerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock_path, supervisor, server = await _make_admin(tmp_path, monkeypatch, None)
    try:
        resp = await _cli("start", "kernel")
        assert resp["ok"] is True
        assert (await _cli("status"))["result"]["services"]["kernel"]["running"] is True
        assert supervisor._registered == set()

        resp = await _cli("stop", "kernel")
        assert resp["ok"] is True
        assert (await _cli("status"))["result"]["services"]["kernel"][
            "running"
        ] is False
    finally:
        server.close()
        await server.wait_closed()
        if os.path.exists(sock_path):
            os.unlink(sock_path)
