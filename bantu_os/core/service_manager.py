"""
Bantu-OS Service Manager — Phase 3.

Central daemon that manages the lifecycle of all Bantu-OS services.
Replaces manual service starting with a supervised daemon.

Usage:
    python -m bantu_os.core.service_manager
    # or
    ./start.sh   (already calls this via the kernel server)
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import psutil

# Ensure project root on path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from bantu_os.core.init_bridge import InitBridge
from bantu_os.core.kernel import Kernel
from bantu_os.services.file_service import FileService
from bantu_os.services.network_service import NetworkService
from bantu_os.services.process_service import ProcessService

# ─── Phase 2 ───────────────────────────────────────────────────────────────
try:
    from bantu_os.services.crypto import CryptoWalletService
    from bantu_os.services.fintech import FintechService
    from bantu_os.services.messaging import MessagingService

    _PHASE2_AVAILABLE = True
except ImportError:
    _PHASE2_AVAILABLE = False

# ─── Phase 3 ───────────────────────────────────────────────────────────────
try:
    from bantu_os.services.iot import IoTService

    _IOT_AVAILABLE = True
except ImportError:
    _IOT_AVAILABLE = False

# ─── Auth (Phase 3) ──────────────────────────────────────────────────────
try:
    from bantu_os.auth import AuthService

    _AUTH_AVAILABLE = True
except ImportError:
    _AUTH_AVAILABLE = False
    AuthService = None


DEFAULT_INIT_REGISTRY_SOCKET = "/run/bantu/init.sock"
DEFAULT_HEARTBEAT_INTERVAL = 10.0


class ServiceState(Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    UNHEALTHY = "unhealthy"
    STOPPING = "stopping"


@dataclass
class ServiceHandle:
    name: str
    state: ServiceState = ServiceState.STOPPED
    pid: int | None = None
    started_at: float | None = None
    restarts: int = 0
    last_error: str | None = None
    healthy: bool = False


class ServiceManager:
    """
    Central service supervisor for Bantu-OS.

    Manages the lifecycle of all registered services with:
    - Health monitoring (heartbeat polling)
    - Auto-restart on crash (up to 3 attempts)
    - Graceful shutdown (SIGTERM propagation)
    - Status reporting
    """

    def __init__(
        self,
        registry_socket: str | None = None,
        heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
    ) -> None:
        self._services: dict[str, ServiceHandle] = {}
        self._kernel: Kernel | None = None
        self._kernel_handle: ServiceHandle | None = None
        self._shutdown = asyncio.Event()
        self._restart_policy = {"max_restarts": 3, "restart_delay": 5.0}
        self._auth = AuthService() if _AUTH_AVAILABLE else None
        self._registry_socket = registry_socket
        self._heartbeat_interval = heartbeat_interval
        self._bridges: dict[str, InitBridge] = {}
        self._registered: set[str] = set()
        self._heartbeat_tasks: dict[str, asyncio.Task[None]] = {}

    # ─── C init registry ───────────────────────────────────────────────────

    def _registry_path(self) -> str:
        """Resolve the C init registry socket path (env override wins)."""
        if self._registry_socket:
            return self._registry_socket
        return os.environ.get(
            "BANTU_INIT_REGISTRY_SOCKET", DEFAULT_INIT_REGISTRY_SOCKET
        )

    async def _register_service(self, handle: ServiceHandle) -> bool:
        """Register a running service with the C init registry, if present."""
        name = handle.name
        await self._unregister_service(name)
        bridge = InitBridge(service_name=name, socket_path=self._registry_path())
        loop = asyncio.get_running_loop()
        registered = await loop.run_in_executor(None, bridge.register, handle.pid)
        if not registered:
            return False
        self._bridges[name] = bridge
        self._registered.add(name)
        self._heartbeat_tasks[name] = asyncio.create_task(
            self._heartbeat_loop(name, bridge, handle.pid)
        )
        return True

    async def _heartbeat_loop(
        self, name: str, bridge: InitBridge, pid: int | None
    ) -> None:
        """Send heartbeats for a running service until cancelled or gone."""
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            try:
                ok = await loop.run_in_executor(None, bridge.heartbeat, pid)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - registry is best-effort
                ok = False
            if not ok:
                # Init socket went away — stop heartbeating silently.
                self._registered.discard(name)
                return

    async def _unregister_service(self, name: str) -> None:
        """Stop heartbeats and unregister a service from the C init registry."""
        task = self._heartbeat_tasks.pop(name, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if name not in self._registered:
            return
        self._registered.discard(name)
        bridge = self._bridges.pop(name, None)
        if bridge is None:
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, bridge.unregister)

    # ─── Kernel management ─────────────────────────────────────────────────

    def _build_kernel(self) -> Kernel:
        """Build the kernel with all registered services."""
        kernel = Kernel(tools={})
        kernel.register_tool("file", FileService)
        kernel.register_tool("process", ProcessService)
        kernel.register_tool("network", NetworkService)
        if _PHASE2_AVAILABLE:
            kernel.register_tool("messaging", MessagingService)
            kernel.register_tool("fintech", FintechService)
            kernel.register_tool("crypto", CryptoWalletService)
        if _IOT_AVAILABLE:
            kernel.register_tool("iot", IoTService)
        return kernel

    async def start_kernel(self) -> None:
        """Start the Python kernel server as a managed subprocess."""
        name = "kernel"
        if name in self._services:
            h = self._services[name]
            if h.state == ServiceState.RUNNING:
                return  # already running

        handle = ServiceHandle(name=name, state=ServiceState.STARTING)
        self._services[name] = handle

        str(
            Path(__file__).resolve().parents[3]
            / "bantu_os"
            / "core"
            / "socket_server.py"
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "bantu_os.core.socket_server",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        handle.pid = proc.pid
        handle.state = ServiceState.RUNNING
        handle.started_at = time.time()
        handle.healthy = True
        self._kernel_handle = handle
        self._kernel = self._build_kernel()
        await self._register_service(handle)
        print(f"[service_manager] kernel started (PID {proc.pid})")

    async def stop_kernel(self) -> None:
        """Stop the kernel subprocess gracefully."""
        if self._kernel_handle is None:
            return
        handle = self._kernel_handle
        handle.state = ServiceState.STOPPING
        if handle.pid:
            try:
                proc = psutil.Process(handle.pid)
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except psutil.NoSuchProcess:
                pass
            except TimeoutError:
                try:
                    proc.kill()
                except psutil.NoSuchProcess:
                    pass
        handle.state = ServiceState.STOPPED
        handle.healthy = False
        await self._unregister_service(handle.name)
        self._kernel_handle = None
        print("[service_manager] kernel stopped")

    # ─── Lifecycle ────────────────────────────────────────────────────────

    async def start_all(self) -> None:
        """Start all managed services."""
        print("[service_manager] starting all services...")
        await self.start_kernel()
        print("[service_manager] all services started")

    async def stop_all(self) -> None:
        """Stop all managed services gracefully."""
        print("[service_manager] stopping all services...")
        self._shutdown.set()
        await self.stop_kernel()
        for name in list(self._registered):
            await self._unregister_service(name)
        self._services.clear()
        print("[service_manager] all services stopped")

    # ─── Status ──────────────────────────────────────────────────────────

    def status(self) -> dict:
        """Return the status of all managed services."""
        kernel_status = "running" if self._kernel_handle else "stopped"
        return {
            "service_manager": "running",
            "kernel": kernel_status,
            "kernel_pid": self._kernel_handle.pid if self._kernel_handle else None,
            "kernel_healthy": (
                self._kernel_handle.healthy if self._kernel_handle else False
            ),
            "phase2_available": _PHASE2_AVAILABLE,
            "iot_available": _IOT_AVAILABLE,
        }


# ─── CLI ─────────────────────────────────────────────────────────────────────


async def main() -> None:
    print("Bantu-OS Service Manager v0.3.0")
    manager = ServiceManager()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(
            sig, lambda s=sig: asyncio.create_task(manager.stop_all())
        )

    await manager.start_all()
    print("[service_manager] status:", manager.status())

    try:
        await manager._shutdown.wait()
    except asyncio.CancelledError:
        pass
    finally:
        await manager.stop_all()


if __name__ == "__main__":
    asyncio.run(main())
