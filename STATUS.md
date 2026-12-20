# Bantu-OS — Project Status

**This is the single source of truth for project status.** README, AGENTS.md, and the docs subdirectory all point here when they need a current snapshot. Edit this file last when a task changes project state.

**Last Updated:** 2026-12-20

---

## Current Phase

**Phase 4 (CI, integrations, security reconciliation) in progress. `v0.2.0` (cross-layer hardening) is the current pre-alpha release, tagged from the verified `main` baseline; `v0.1.0` was the first public pre-alpha.**

Working stack: Linux kernel → C init (PID 1) → Rust shell REPL → Python AI kernel + services. The canonical end-to-end demo boots the full stack and exercises the wired service bridge.

---

## Verification — 2026-12-20

| Gate | Result | Evidence |
|---|---|---|
| Python tests | ✅ Pass | `425 passed, 8 skipped, 33 warnings` via `python3 -m pytest tests/ -q --tb=short` |
| Rust tests | ✅ Pass | 25 library + 25 binary unit + 18 integration tests passed via `cd shell && cargo test --lib --tests` |
| C compilation | ✅ Pass | `cd init && make clean && make` with `-Wall -Wextra -Werror` |
| C tests | ✅ Pass | `make -C init test` — service tests and 3 IPC tests pass |
| Ruff | ✅ Pass | `python3 -m ruff check bantu_os/ tests/` — all checks passed |
| Black | ✅ Pass | `python3 -m black --check bantu_os/ tests/` — 156 files unchanged |
| Full-stack demo | ✅ Pass | `bash scripts/demo.sh` exits 0; steps 1–11 pass (it pauses for Enter on stdin, so pipe newlines when run non-interactively) |
| Docker image | ⚠️ Pending runner | Local runner has neither Docker nor Podman; must be built on a Docker-capable runner |
| GitHub Actions | ⚠️ Blocked externally | GitHub reports the repository account is locked due to a billing issue; local equivalent gates passed |

The 8 skips are environment-dependent, not failures: PID 1 not visible in this container's PID namespace, no outbound IPv4 route for local-IP detection, and the credential-gated messaging/fintech/crypto providers.

The suite emits 33 non-failing warnings: existing async-marker warnings, aiohttp application-key warnings, socket-test coroutine warnings, and a constrained `/proc/vmstat` environment. They do not fail the gate.

---

## Recent Merges (2026-12-19 → 2026-12-20)

| PR | Change |
|---|---|
| #27 | Keyless kernel boot — providers defer the missing-key check to `generate()` |
| #28 | HTTP API ↔ kernel socket reconciliation, with a real-socket integration test |
| #29 | C IPC FIFOs locked to `0600`; `ipc.c` built under `-Werror`; IPC tests added to CI config |
| #30 | ChromaDB 0.6 legacy-config repair |
| #31 | Real AI paths — `AIService.invoke()` through the kernel; web search and messaging wired |
| #32 | Socket-server `--socket/--provider/--model/--api-key` options (supersedes #10) |
| #33 | Admin CLI ↔ service manager contract aligned; admin socket locked to `0600` |
| #34 | Intent kernel uses the real LLM planner (`GoalPlanner` gets `kernel.llm`) |
| #35 | Ruff and Black gates clean (722 → 0 findings, no behaviour change) |
| #36 | Shell unknown commands and shell syntax reach the `sh -c` fallback; readable tool errors |
| #37 | Shell survives Ctrl+C, shows login state in the prompt, Tab-completes paths and `ai` subcommands |
| #38 | Read and write IPC FIFOs get distinct paths; non-blocking write-FIFO open |
| #39 | Shell AI confirmation prompt re-asks until valid, states the choice, aborts on EOF/Ctrl+C |
| #40 | Sandbox-sensitive PID 1 and local-IP tests skip honestly when the environment cannot support them |
| #41 | `docs/SHELL.md` matches the shipped shell |
| #42 | Core service manager registers services with the C init registry socket, heartbeats, unregisters |
| #43 | Admin-CLI daemon services register/heartbeat/unregister with the C init registry via `Supervisor` |

---

## Security Review — 2026-08-03

**Re-run result:** security reconciliation completed for the release baseline.

- Unix socket permissions hardened from world-readable/writable `0666` to owner-only `0600`.
- API-key JSON persistence now uses an atomic temporary-file replacement and owner-only `0600` permissions.
- API-key creation now requires `Authorization: Bearer $BANTU_ADMIN_API_KEY`; verification remains the only unauthenticated API auth endpoint.
- Password hashing uses PBKDF2-HMAC-SHA256 with 600,000 iterations and constant-time digest comparison.
- No generated ChromaDB files or compiled binaries are included in the reconciled source change set.
- Known production gaps remain: HMAC/replay protection for IPC, full-disk encryption, TPM attestation, and a Docker-capable image build verification.

---

## What's Working

The following execute end-to-end against the live kernel/shell pair on a fresh demo boot:

| # | Capability | Source |
|---|------------|--------|
| 1 | Kernel ping / health check | `core/socket_server.py` |
| 2 | File service: read, write, copy, move, delete | `services/file_service.py` |
| 3 | Process service: list, system stats, existence | `services/process_service.py` |
| 4 | Network service: DNS, local IP, port check | `services/network_service.py` |
| 5 | Hardware service: CPU, memory, disk telemetry | `services/hardware/` |
| 6 | IoT service: device list, scan, telemetry | `services/iot/` |
| 7 | Messaging service: send, receive, channels | `services/messaging/` |
| 8 | Rust shell REPL: built-in tools, `sh -c` fallback, history, Tab completion, Ctrl+C survival, login-state prompt | `shell/src/` |
| 9 | Intent kernel streaming protocol, planned by the kernel's LLM manager | `core/intent/` |
| 10 | Authenticated network API | `api/` |
| 11 | Services register/heartbeat/unregister with the C init registry socket (`/run/bantu/init.sock`, override `BANTU_INIT_REGISTRY_SOCKET`) | `core/service_manager.py`, `services/supervisor.py` |
| 12 | C init IPC: per-process read/write FIFOs at `0600`, distinct paths | `init/ipc/ipc.c` |

---

## What's Next

1. Build and run the Docker image on a Docker-capable runner, then exercise the container health check and boot path.
2. Untrack the compiled C artifacts committed under `init/` (`init/bantu-init`, `init/bantu_init`, `*.o`, `init/tests/test_services`), which the contribution rules already forbid, and gitignore them.
3. Decide the Ruff/Python floor question: the repo has no `[tool.ruff]` config while `pyproject.toml` declares `python >=3.9`, and the lint cleanup assumes 3.10+ annotations. Add explicit Ruff config or raise the floor.
4. Implement IPC authentication and replay protection before exposing the TCP listener beyond localhost.
5. Resolve the existing pytest async-marker warnings.
6. Continue Phase 4 integration-provider tests with credentials isolated from source control.

---

## Build & Test

```bash
python3 -m pytest tests/ -q --tb=short
cd shell && cargo test --lib --tests
cd ../init && make clean && make
cd .. && python3 -m ruff check bantu_os/ tests/
cd .. && python3 -m black --check bantu_os/ tests/
bash scripts/demo.sh
```

---

## Contribution Rules

- One status doc: this file.
- One demo: `scripts/demo.sh`.
- Do not commit ChromaDB runtime files, coverage output, Rust targets, or compiled C binaries.
- Run the Python, Rust, C, Ruff, Black, and demo gates before opening a PR.
