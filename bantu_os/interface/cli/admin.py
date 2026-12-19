#!/usr/bin/env python3
"""bantu-admin: CLI client for the Bantu-OS Service Manager.

Usage:
    bantu-admin status              Show all services
    bantu-admin start <service>     Start a service (kernel|shell|api)
    bantu-admin stop <service>      Stop a service
    bantu-admin restart <service>   Restart a service
    bantu-admin logs <service>      Show last 100 log lines
    bantu-admin ping                Ping the daemon
    bantu-admin shutdown            Shutdown the daemon
    bantu-admin --help              Show this help

Requires the service_manager daemon (bantu_os/services/service_manager.py) to be
running. The wire contract lives in that module's docstring:

  request:  {"cmd": "<verb>"} or {"cmd": "<verb>", "service": "<name>"}
  success:  {"ok": true,  "result": {...}}
  failure:  {"ok": false, "error": "<message>"}

  status   → result: {"services": {<name>: {"running", "pid", "log", "socket"}}}
  start    → result: {"service", "status": "running", "message": "<n> started"}
  stop     → result: {"service", "status": "stopped", "message": "<n> stopped"}
  restart  → result: {"service", "status": "running", "message": "<n> restarted"}
  logs     → result: {"service", "lines": [str, ...], "count": int}
  ping     → result: "pong"
  shutdown → result: {"message": "shutting down"}
"""

from __future__ import annotations

import argparse
import json
import socket
import sys

SOCK_PATH = "/tmp/bantu-admin.sock"
TIMEOUT = 5.0
SERVICES = ["kernel", "shell", "api"]


def send_command(cmd: str, service: str | None = None) -> dict:
    """Send a JSON command to the admin socket and return the response."""
    payload: dict = {"cmd": cmd}
    if service:
        payload["service"] = service

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(TIMEOUT)
        sock.connect(SOCK_PATH)
        sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
        sock.shutdown(socket.SHUT_WR)
        data = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return json.loads(data.decode("utf-8"))
    except (FileNotFoundError, ConnectionRefusedError):
        return {"ok": False, "error": f"Daemon not running at {SOCK_PATH}"}
    except TimeoutError:
        return {"ok": False, "error": "Daemon timeout"}
    except json.JSONDecodeError:
        return {"ok": False, "error": "Invalid response from daemon"}
    except Exception as e:  # noqa: BLE001 - boundary catch
        return {"ok": False, "error": str(e)}
    finally:
        sock.close()


def print_status(services: dict) -> None:
    """Pretty-print the ``services`` map from a status response."""
    print(f"{'Service':<12} {'PID':<8} {'Running':<10} {'Socket/Log'}")
    print("-" * 60)
    for name, info in services.items():
        pid = info.get("pid") or "—"
        running = "🟢 yes" if info.get("running") else "🔴 no"
        socket_info = info.get("socket") or info.get("log") or "—"
        print(f"{name:<12} {pid!s:<8} {running:<10} {socket_info}")


def fail(resp: dict) -> None:
    """Print the error from a failed response and exit non-zero."""
    print(f"Error: {resp.get('error', 'unknown error')}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="bantu-admin", description="Bantu-OS Service Manager CLI"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show service status")
    sub.add_parser("ping", help="Ping the daemon")

    for verb, help_text in (
        ("start", "Start a service"),
        ("stop", "Stop a service"),
        ("restart", "Restart a service"),
    ):
        p = sub.add_parser(verb, help=help_text)
        p.add_argument("service", choices=SERVICES, help=f"Service to {verb}")

    logs = sub.add_parser("logs", help="Show service logs (last 100 lines)")
    logs.add_argument("service", choices=SERVICES, help="Service whose logs to show")

    sub.add_parser("shutdown", help="Shutdown the daemon")

    user_add = sub.add_parser("user-add", help="Register a new user")
    user_add.add_argument("username", help="Username")
    user_add.add_argument(
        "--api-key", help="Optional API key (auto-generated if omitted)"
    )

    user_rm = sub.add_parser("user-rm", help="Remove a user")
    user_rm.add_argument("username", help="Username to remove")

    sub.add_parser("users", help="List all registered users")

    args = parser.parse_args()

    if args.cmd == "status":
        resp = send_command("status")
        if not resp.get("ok"):
            fail(resp)
        print_status(resp["result"]["services"])

    elif args.cmd == "ping":
        resp = send_command("ping")
        if not resp.get("ok"):
            fail(resp)
        print("Daemon is alive")

    elif args.cmd == "logs":
        resp = send_command("logs", args.service)
        if not resp.get("ok"):
            fail(resp)
        print("\n".join(resp["result"]["lines"]))

    elif args.cmd in ("start", "stop", "restart"):
        resp = send_command(args.cmd, args.service)
        if not resp.get("ok"):
            fail(resp)
        print(resp["result"]["message"])

    elif args.cmd == "shutdown":
        resp = send_command("shutdown")
        if not resp.get("ok"):
            fail(resp)
        print(resp["result"]["message"])
        sys.exit(0)

    elif args.cmd == "user-add":
        resp = send_command("user_add", args.username)
        if not resp.get("ok"):
            fail(resp)
        print(
            resp["result"]["message"]
            if isinstance(resp["result"], dict)
            else resp["result"]
        )

    elif args.cmd == "user-rm":
        resp = send_command("user_rm", args.username)
        if not resp.get("ok"):
            fail(resp)
        print(
            resp["result"]["message"]
            if isinstance(resp["result"], dict)
            else resp["result"]
        )

    elif args.cmd == "users":
        resp = send_command("users")
        if not resp.get("ok"):
            fail(resp)
        print(resp["result"])


if __name__ == "__main__":
    main()
