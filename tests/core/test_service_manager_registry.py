"""
Tests for the C init registry wiring in bantu_os.core.service_manager.

A fake init registry socket (speaking the JSON-line protocol of
init/registry_socket.c) stands in for the real C init.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from bantu_os.core import service_manager
from bantu_os.core.service_manager import ServiceManager

KERNEL_PID = 424242


class FakeInitRegistry:
    """Minimal Unix socket server speaking the init registry protocol."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.requests: list[dict] = []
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
                    self.requests.append(payload)
                    response = {"ok": True, "message": payload.get("cmd")}
                    conn.sendall((json.dumps(response) + "\n").encode())

    def by_cmd(self, cmd: str) -> list[dict]:
        return [r for r in self.requests if r.get("cmd") == cmd]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._server.close()
        self.path.unlink(missing_ok=True)


class FakeProcess:
    def __init__(self, pid: int | None = None) -> None:
        self.pid = pid

    def terminate(self) -> None:
        pass

    async def wait(self) -> int:
        return 0


async def _fake_create_subprocess_exec(*args, **kwargs) -> FakeProcess:
    return FakeProcess(pid=KERNEL_PID)


async def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


@pytest.fixture
def fake_registry(tmp_path: Path):
    registry = FakeInitRegistry(tmp_path / "init.sock")
    try:
        yield registry
    finally:
        registry.close()


@pytest.fixture
def no_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service_manager.asyncio,
        "create_subprocess_exec",
        _fake_create_subprocess_exec,
    )
    monkeypatch.setattr(service_manager.psutil, "Process", FakeProcess)


class TestRegistryWiring:
    async def test_register_heartbeat_unregister(
        self, fake_registry: FakeInitRegistry, no_subprocess: None
    ) -> None:
        manager = ServiceManager(
            registry_socket=str(fake_registry.path), heartbeat_interval=0.05
        )
        await manager.start_all()

        register = fake_registry.by_cmd("register")
        assert len(register) == 1
        assert register[0]["name"] == "kernel"
        assert register[0]["pid"] == KERNEL_PID

        assert await _wait_for(
            lambda: len(fake_registry.by_cmd("heartbeat")) >= 2
        ), "expected at least two heartbeats while running"
        heartbeat = fake_registry.by_cmd("heartbeat")[0]
        assert heartbeat["name"] == "kernel"
        assert heartbeat["pid"] == KERNEL_PID

        await manager.stop_all()

        unregister = fake_registry.by_cmd("unregister")
        assert len(unregister) == 1
        assert unregister[0]["name"] == "kernel"

        heartbeats_after_stop = len(fake_registry.by_cmd("heartbeat"))
        await asyncio.sleep(0.2)
        assert len(fake_registry.by_cmd("heartbeat")) == heartbeats_after_stop

    async def test_env_var_selects_registry_socket(
        self,
        fake_registry: FakeInitRegistry,
        no_subprocess: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BANTU_INIT_REGISTRY_SOCKET", str(fake_registry.path))
        manager = ServiceManager(heartbeat_interval=0.05)
        await manager.start_all()
        assert [r["name"] for r in fake_registry.by_cmd("register")] == ["kernel"]
        await manager.stop_all()
        assert [r["name"] for r in fake_registry.by_cmd("unregister")] == ["kernel"]

    async def test_missing_socket_is_silent(
        self, tmp_path: Path, no_subprocess: None
    ) -> None:
        manager = ServiceManager(
            registry_socket=str(tmp_path / "absent" / "init.sock"),
            heartbeat_interval=0.05,
        )
        await manager.start_all()
        assert manager.status()["kernel"] == "running"
        await asyncio.sleep(0.1)
        await manager.stop_all()
        assert manager.status()["kernel"] == "stopped"
        assert manager._registered == set()
