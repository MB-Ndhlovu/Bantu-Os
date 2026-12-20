"""Service Manager daemon for Bantu-OS.

Listens on ADMIN_SOCK_PATH (/tmp/bantu-admin.sock, mode 0600 — owner only) for
the bantu-admin CLI (bantu_os/interface/cli/admin.py) and manages the lifecycle
of Bantu-OS services via the Supervisor.

Wire protocol — one JSON object per line, newline-terminated.

Requests:
  {"cmd": "ping"}
  {"cmd": "status"}
  {"cmd": "start",   "service": "kernel"}
  {"cmd": "stop",    "service": "kernel"}
  {"cmd": "restart", "service": "kernel"}
  {"cmd": "logs",    "service": "kernel"}
  {"cmd": "shutdown"}

``service`` is the service name (kernel | shell | api). For backward
compatibility the daemon also accepts the legacy keys ``arg`` and ``name`` in
place of ``service``.

Responses — always the envelope {"ok": true, "result": ...} on success or
{"ok": false, "error": "..."} on failure:

  ping     → result: "pong"
  status   → result: {"services": {<name>: {"running": bool,
                                            "pid": int | null,
                                            "log": str,
                                            "socket": str | null}}}
  start    → result: {"service": <name>, "status": "running",
                      "message": "<name> started"}
  stop     → result: {"service": <name>, "status": "stopped",
                      "message": "<name> stopped"}
  restart  → result: {"service": <name>, "status": "running",
                      "message": "<name> restarted"}
  logs     → result: {"service": <name>, "lines": [str, ...], "count": int}
                      (at most TAIL_LINES trailing lines)
  shutdown → result: {"message": "shutting down"}  (then the daemon exits)

Services started here are also registered with the C init registry socket
(``BANTU_INIT_REGISTRY_SOCKET``, default /run/bantu/init.sock) through the
Supervisor: register on start, heartbeat while running, unregister on stop.
A missing registry socket is tolerated (the daemon reads supervisor state).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from pathlib import Path
from typing import Any

from bantu_os.services.supervisor import (
    Supervisor,
)

logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
logger = logging.getLogger("service_manager")

ADMIN_SOCK_PATH = "/tmp/bantu-admin.sock"
ADMIN_SOCK_MODE = 0o600
TAIL_LINES = 100


def _extract_service(req: dict[str, Any]) -> str | None:
    """Return the target service name from a request, or None."""
    for key in ("service", "arg", "name"):
        value = req.get(key)
        if value:
            return str(value)
    return None


class AdminProtocol(asyncio.Protocol):
    """Handle JSON commands from bantu-admin CLI.

    The CLI sends one request line and then half-closes its write side
    (``shutdown(SHUT_WR)``) and reads until EOF. To match that, the connection
    is closed once the client has half-closed and every buffered request has
    been answered. A client that keeps the connection open can still send
    several request lines and read one response line per request.
    """

    __slots__ = ("_client_eof", "_pending", "buffer", "supervisor", "transport")

    def __init__(self, supervisor: Supervisor) -> None:
        self.supervisor = supervisor
        self.transport: asyncio.Transport | None = None
        self.buffer: bytearray = bytearray()
        self._client_eof = False
        self._pending = 0

    def connection_made(self, transport: asyncio.Transport) -> None:
        self.transport = transport

    def eof_received(self) -> bool:
        # Keep the write side open so pending replies can still be sent.
        self._client_eof = True
        self._maybe_close()
        return True

    def data_received(self, data: bytes) -> None:
        self.buffer.extend(data)
        while b"\n" in self.buffer:
            line_bytes, self.buffer = self.buffer.split(b"\n", 1)
            line = line_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            self._pending += 1
            asyncio.create_task(self._process(line))

    def _maybe_close(self) -> None:
        if self._client_eof and self._pending == 0 and not self.buffer.strip():
            transport, self.transport = self.transport, None
            if transport is not None:
                transport.close()

    async def _process(self, line: str) -> None:
        try:
            await self._handle(line)
        finally:
            self._pending -= 1
            self._maybe_close()

    async def _handle(self, line: str) -> None:
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            await self._send({"ok": False, "error": f"Invalid JSON: {e}"})
            return
        if not isinstance(req, dict):
            await self._send({"ok": False, "error": "Request must be a JSON object"})
            return

        cmd = req.get("cmd", "")
        service = _extract_service(req)

        try:
            if cmd == "ping":
                await self._send({"ok": True, "result": "pong"})

            elif cmd == "status":
                services = self.supervisor.status()
                await self._send({"ok": True, "result": {"services": services}})

            elif cmd in ("start", "stop", "restart"):
                if not service:
                    await self._send({"ok": False, "error": "service name required"})
                    return
                if service not in self.supervisor.services:
                    await self._send(
                        {"ok": False, "error": f"unknown service: {service}"}
                    )
                    return

                if cmd == "start":
                    ok = await self.supervisor.start_service(service)
                    past, state = "started", "running"
                elif cmd == "stop":
                    ok = await self.supervisor.stop_service(service)
                    past, state = "stopped", "stopped"
                else:
                    ok = await self.supervisor.restart_service(service)
                    past, state = "restarted", "running"

                if not ok:
                    await self._send(
                        {"ok": False, "error": f"failed to {cmd} {service}"}
                    )
                    return
                await self._send(
                    {
                        "ok": True,
                        "result": {
                            "service": service,
                            "status": state,
                            "message": f"{service} {past}",
                        },
                    }
                )

            elif cmd == "logs":
                if not service:
                    await self._send({"ok": False, "error": "service name required"})
                    return
                if service not in self.supervisor.services:
                    await self._send(
                        {"ok": False, "error": f"unknown service: {service}"}
                    )
                    return
                log_path = self.supervisor.services[service].log_file
                try:
                    lines = log_path.read_text(encoding="utf-8").splitlines()
                except FileNotFoundError:
                    await self._send(
                        {"ok": False, "error": f"log not found: {log_path}"}
                    )
                    return
                tail = lines[-TAIL_LINES:]
                await self._send(
                    {
                        "ok": True,
                        "result": {
                            "service": service,
                            "lines": tail,
                            "count": len(tail),
                        },
                    }
                )

            elif cmd == "shutdown":
                await self._send({"ok": True, "result": {"message": "shutting down"}})
                self.supervisor._shutdown_requested = True

            else:
                await self._send({"ok": False, "error": f"Unknown cmd: {cmd}"})

        except Exception as e:  # noqa: BLE001 - boundary catch
            await self._send({"ok": False, "error": str(e)})

    async def _send(self, payload: dict) -> None:
        if self.transport is None:
            return
        data = json.dumps(payload).encode("utf-8") + b"\n"
        self.transport.write(data)


async def create_admin_server(
    supervisor: Supervisor,
    sock_path: str = ADMIN_SOCK_PATH,
) -> asyncio.AbstractServer:
    """Bind the admin socket, restrict it to the owner (0600), return the server."""
    if os.path.exists(sock_path):
        os.unlink(sock_path)

    loop = asyncio.get_running_loop()
    server = await loop.create_unix_server(
        lambda: AdminProtocol(supervisor),
        path=sock_path,
    )
    os.chmod(sock_path, ADMIN_SOCK_MODE)
    logger.info("Service manager listening on %s (%o)", sock_path, ADMIN_SOCK_MODE)
    return server


async def run_daemon(project_root: Path, sock_path: str = ADMIN_SOCK_PATH) -> None:
    """Start the service manager daemon."""
    supervisor = Supervisor()
    supervisor.register_services(project_root)

    loop = asyncio.get_running_loop()

    def shutdown_signal(sig: signal.Signals) -> None:
        logger.info("Received %s, shutting down...", sig.name)
        supervisor._shutdown_requested = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown_signal, sig)

    server = await create_admin_server(supervisor, sock_path)

    try:
        await supervisor.run()
    finally:
        server.close()
        await server.wait_closed()
        if os.path.exists(sock_path):
            os.unlink(sock_path)


def main() -> None:
    project_root = Path(__file__).resolve().parents[2]
    asyncio.run(run_daemon(project_root))


if __name__ == "__main__":
    main()
