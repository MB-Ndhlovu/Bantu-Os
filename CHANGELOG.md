# Changelog

All notable changes to Bantu-OS are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [Unreleased]

### Planned

- IPC authentication and replay protection before exposing the TCP listener beyond localhost
- Docker-capable image build and boot verification
- Raspberry Pi hardware prototype
- Additional live-provider integration tests with credentials isolated from source control
- Resolution of the remaining pytest async-marker warnings

---

## [0.2.0] — unreleased

**Cross-layer hardening release.** Lands the fixes and shell/init work from PRs #27–#43: the layers are now wired to each other end to end, the C init builds from source in a clean checkout, and the shell survives interactive use.

### Added

- `--provider`, `--model`, and `--api-key` options on the kernel socket server (#32)
- `GoalPlanner` now plans with the session kernel's own LLM (#34)
- Shell: Ctrl+C is survivable, the prompt shows login state, and path and `ai` subcommand completion is available (#37)
- Shell: AI confirmations re-prompt until a valid choice is made, and abort cleanly on EOF or Ctrl+C (#39)
- Service manager registers its services with the C init registry socket (#42), including the admin daemon services (#43)
- IPC tests are built and run in the CI config; the C init build now compiles `ipc.c` (#29)

### Changed

- HTTP API reconciled with the kernel socket line protocol, with a real-socket test (#28)
- AI service and engine tools wired to the real kernel and services instead of placeholders (#31)
- `bantu-admin` CLI and the service manager contract aligned (#33)
- Shell documentation matches current shell behaviour (`SHELL.md`) (#41)
- Compiled C artifacts (`init/bantu-init`, `init/bantu_init`, `*.o`, `init/tests/test_services`) are no longer tracked in git; build output is ignored
- Ruff and Black gates pass across `bantu_os/` and `tests/` (#35)

### Fixed

- Kernel boots without an LLM key; LLM calls fail at call time when no key is set (#27)
- C init IPC FIFOs restricted to `0600` permissions (#29)
- Read and write IPC FIFOs given distinct paths (#38)
- Legacy ChromaDB collection configs are repaired when opened (#30)
- Admin socket locked to `0600` (#33)
- Shell routes unknown commands to the `sh` fallback and prints readable tool errors (#36)
- Environment-dependent PID 1 and local-IP kernel tests skip cleanly in sandboxes (#40)

### Verification

- Python: `425 passed, 8 skipped`
- Rust: shell library and binary tests passed (25 each) plus 18 integration tests
- C init: built with `-Wall -Wextra -Werror`; service registry and IPC tests passed
- Ruff and Black checks passed
- Full-stack demo (`bash scripts/demo.sh`) completed successfully

### Known limitations

- GitHub Actions still fails every job before any step runs (repository billing lock); local gates are the verification path
- The Docker image build has not been verified (no Docker or Podman on the verification machine)
- Credential-gated messaging, fintech, and crypto providers are not exercised without provider keys

---

## [0.1.0] — 2026-08-04

**First public pre-alpha release.** This release establishes the working cross-layer foundation of Bantu-OS: a Linux-based, AI-native operating-system layer built with C, Rust, and Python.

### Added

- C init system with PID 1 lifecycle management, signal handling, service registry, and registry socket wiring
- Rust AI shell with REPL history, tab completion, natural-language command parsing, tool dispatch, and Unix-socket bridge
- Python AI engine with kernel, LLM manager, provider abstraction, agentic loop, memory, and knowledge graph
- Intent kernel with goal planning, execution monitoring, retries, confirmation gates, and streaming socket frames
- File, process, network, hardware, IoT, messaging, fintech, and crypto service layers
- Authenticated network API with API-key management and password hashing
- ChromaDB-backed persistent vector memory
- One-command full-stack demo via `bash scripts/demo.sh`
- MIT licensing, contributor guidance, architecture documentation, and GitHub Actions quality gates

### Verification

- Python: `384 passed, 4 skipped`
- Rust: 13 library tests, 13 binary tests, and 4 integration tests passed
- C init: compiled with `-Wall -Wextra -Werror`
- Ruff and Black checks passed
- Full-stack demo completed successfully

### Known limitations

- This is a pre-alpha developer release, not a production operating system image
- External provider integrations require user-supplied credentials and live-provider coverage is still expanding
- Docker image verification is pending a Docker-capable runner
- GitHub Actions was unavailable during release preparation because the repository account was locked by a billing issue; equivalent local gates passed

---

## Future roadmap

### 0.2.0 — Connectivity

- Messaging: email (SMTP), SMS via Twilio, and Telegram bot
- Fintech: Stripe, M-Pesa STK push, Flutterwave, and Paystack
- Crypto: ETH/ERC-20 multi-chain wallet operations

### 0.3.0 — Ecosystem

- IoT: MQTT broker client, device registry, and sensor ingestion
- Hardware monitoring: CPU, RAM, disk, network, GPIO, and USB
- Multi-user sessions with isolated AI contexts, token budgets, and tool permissions
- ServiceManager discovery, health checks, auto-restart, and event hooks

[Unreleased]: https://github.com/MB-Ndhlovu/Bantu-Os/compare/v0.1.0...HEAD
[0.2.0]: https://github.com/MB-Ndhlovu/Bantu-Os/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/MB-Ndhlovu/Bantu-Os/releases/tag/v0.1.0
