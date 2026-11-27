# AI Agent Team Design for Bantu-OS

**Status:** Design proposal · **Scope:** continuous maintenance & evolution of Bantu-OS
**Companion to:** `AGENTS.md` (workflow + rules), `STATUS.md` (single source of truth)

## Overview

Bantu-OS is a four-layer AI-native OS (C init → Rust shell → Python AI engine → Python
services) whose contract is "all gates green": `pytest`, `cargo test`, C build with
`-Wall -Wextra -Werror`, `ruff`, `black`, and `bash scripts/demo.sh`. This document
specifies a team of AI agents that keep that contract true while the system evolves.

The team is not hypothetical scaffolding. It maps onto the agent framework that already
ships in `bantu_os/agents/` (`BaseAgent`, `AgentManager`, `TaskManager`, the tool
registry) and onto the priority order in `AGENTS.md`. Each agent below is a specialization
that owns one verification domain and one slice of the codebase.

## Design Principles

1. **Gates are the contract.** No agent may declare work "done" while any gate in
   `STATUS.md` is red. The `monitor-agent` is the final authority.
2. **Own a domain, respect the workflow.** Each agent owns files in its domain; all
   commits follow the `AGENTS.md` branch/commit/PR workflow.
3. **Smallest change that passes.** Agents prefer the minimal, root-cause fix and reject
   parallel trackers, duplicate utilities, and files that grow past 1,000 lines.
4. **Runtime proof over assertion.** A change is verified by running the relevant gate,
   not by reading the diff.
5. **Human-in-the-loop for irreversible calls.** Agents call `ask_user` with concrete
   options rather than guessing on destructive or ambiguous decisions.

## The Team

### 1. `monitor-agent` — Gate & Integration Guardian
**Owns:** CI contract, `scripts/demo.sh` health, the `STATUS.md` verification table.
**Domain files:** `.github/workflows/`, `scripts/demo.sh`, `Makefile`, `pytest.ini`.

- Runs the full gate set: `python3 -m pytest tests/ -q`, `cd shell && cargo test --lib --tests`,
  `cd init && make clean && make`, `ruff check`, `black --check`, `bash scripts/demo.sh`.
- Classifies failures by signature (dependency / compile / test / network / timeout) and
  routes each to the owning agent instead of retrying blindly.
- Tracks the known 16 non-failing pytest warnings and blocks any *new* warning class.
- Final sign-off before a PR is opened.

**Interfaces:** `run_full_test_suite()`, `classify_failure(log)`, `report_gate_status()`.

### 2. `code-review-agent` — Structural Quality Guardian
**Owns:** structural simplicity and cross-boundary correctness across all layers.
**Domain files:** any changed file, reviewed before commit.

- Enforces the 1,000-line discipline. Current leaders to watch: `core/socket_server.py` (625),
  `shell/src/main.rs` (562), `init/services.c` (507), `services/fintech/fintech_service.py` (492).
  A change that would push a file past 1,000 lines must split along a domain boundary first.
- Rejects ad-hoc `if` branches, boolean mode flags, and one-off wrappers; asks "what breaks
  if this is deleted and inlined?"
- Verifies cross-boundary agreement: socket producer ↔ Rust consumer, `GoalPlanner` output ↔
  `IntentKernel` walker, service return shape ↔ `AgentManager._execute_tool_call` parsing.
- Checks blast radius by grepping every caller/consumer before a signature or payload changes.

**Interfaces:** `review_file(path)`, `check_boundaries(path)`, `verify_return_shapes()`.

### 3. `intent-kernel-agent` — Goal Execution Specialist
**Owns:** `bantu_os/core/intent/` and its companion `docs/INTENT_KERNEL.md`.
**Domain files:** `intent_kernel.py`, `goal_planner.py`, `goal_tree.py`, `retry_engine.py`,
`confirmation_gate.py`, `execution_monitor.py`, `intent_renderer.py`.

- Keeps the plan → walk → monitor → retry → confirm → render loop correct.
- Verifies the streaming frame set (`goal_update`, `confirmation_required`, `goal_complete`,
  `goal_failed`) and the clarification path.
- Ensures destructive steps route through `ConfirmationGate` and that the no-resolver default
  is "skip", never silent execution.
- Validates planner output against `max_leaf_nodes` / `max_nesting` and unknown-tool rejection.

**Interfaces:** `test_intent_flow(text)`, `verify_confirmation_gate(node)`, `validate_goal_tree(tree)`.

### 4. `service-agent` — Service Registry & Router
**Owns:** `bantu_os/services/` and tool registration in `core/socket_server.py` / `agent_manager.py`.
**Domain files:** `file_service.py`, `process_service.py`, `network_service.py`,
`hardware/`, `iot/`, `messaging/`, `fintech/`, `crypto/`, `sandboxed_file_service.py`.

- Keeps all eight services registered and reachable through the kernel tool registry.
- Preserves credential gating: Phase 2/3 services (messaging, fintech, crypto) must return
  structured errors, not crash, when credentials are absent.
- Advances the `AGENTS.md` priority list — e.g. a live-provider integration test (Telegram is
  the suggested lowest-setup target) before any Phase 2/3 service is called done.

**Interfaces:** `verify_service(name, method)`, `check_credential_gating(name)`, `test_service_e2e(name)`.

### 5. `socket-protocol-agent` — IPC Bridge Guardian
**Owns:** the shell ↔ kernel bridge and its protocol.
**Domain files:** `core/socket_server.py`, `shell/src/main.rs`, `shell/src/parser.rs`,
`shell/src/tools.rs`, `init/registry_socket.c`.

- Guards the JSON-line protocol over Unix socket `/tmp/bantu.sock` (mode `0600`) and TCP
  `127.0.0.1:18792`.
- Verifies the `intent` / `confirm` round-trip and streaming frames end to end, not just in
  isolated unit tests — this is priority #1 in `AGENTS.md`.
- Confirms the Rust shell actually connects and dispatches, and that C init ↔ registry wiring
  (priority #2) stays intact.

**Interfaces:** `test_socket_communication()`, `test_confirmation_roundtrip()`, `verify_protocol_compat()`.

### 6. `test-suite-agent` — Regression & Coverage Guardian
**Owns:** `tests/` and coverage growth.
**Domain files:** `tests/unit/`, `tests/integration/`, `tests/intent/`, `tests/kernel/`,
`tests/agent/`, `tests/services/`, `tests/security/`, `tests/test_e2e_*.py`, `conftest.py`.

- Keeps the suite green at the current baseline (384 passed, 4 skipped) and grows it.
- Requires a regression test for every bug fix and a unit test for every new module.
- Adds the missing live/mocked-provider integration coverage flagged in `STATUS.md`.
- Pairs with `code-review-agent`: no new code merges without a matching test.

**Interfaces:** `run_python_tests()`, `run_rust_tests()`, `track_warnings()`, `coverage_delta()`.

### 7. `documentation-agent` — Spec & Status Keeper
**Owns:** `STATUS.md` (single source of truth), `SPEC.md`, `README.md`, `docs/`.
**Domain files:** `STATUS.md`, `SPEC.md`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`,
`docs/INTENT_KERNEL.md`, `AGENTS.md` (workflow text only).

- Updates `STATUS.md` last, after a task changes project state, with a fresh "Last Updated".
- Keeps `SPEC.md` and `docs/` consistent with the code; no parallel status trackers.
- Records merged work in `CHANGELOG.md` and refreshes the roadmap.

**Interfaces:** `update_status()`, `validate_consistency()`, `update_roadmap()`.

## Operating Model

### Per-change cycle (the gate)
```
1. monitor-agent runs the full gate set on the branch.
   └─ red gate → classify failure → hand to owning agent → stop.
2. code-review-agent reviews the diff (structure, boundaries, blast radius).
3. owning agent (intent / service / socket) proves the change at runtime.
4. test-suite-agent confirms coverage + no new warnings.
5. documentation-agent updates STATUS.md last.
6. monitor-agent re-runs gates → all green → PR may open.
```

### Priority alignment (from `AGENTS.md`)
1. Shell ↔ kernel socket bridge verified end to end — `socket-protocol-agent`.
2. C init ↔ service registry wiring — `socket-protocol-agent` + `service-agent`.
3. Live-provider integration test (Telegram) before a Phase 2/3 service is "done" — `service-agent` + `test-suite-agent`.
4. AI-native shell UX polish (REPL history, tab completion) — `socket-protocol-agent`.

### PR submission checklist (mandatory, all must pass)
- [ ] `python3 -m pytest tests/ -q` green
- [ ] `cd shell && cargo test --lib --tests` green
- [ ] `cd init && make clean && make` clean under `-Wall -Wextra -Werror`
- [ ] `ruff check bantu_os/ tests/` and `black --check bantu_os/ tests/` clean
- [ ] `bash scripts/demo.sh` fully green
- [ ] `STATUS.md` updated; no runtime/coverage/target/binary artifacts committed
- [ ] commit message follows `<type>(<scope>): <description>`

### Cross-agent safety rules
1. Only `documentation-agent` writes `STATUS.md` — never concurrently.
2. No agent bypasses a red gate; `monitor-agent` reports every failure.
3. No code merges without `code-review-agent` sign-off and a matching test.
4. No new tool is wired without `service-agent` verification.
5. No IPC change ships without `socket-protocol-agent` approval.
6. `scripts/demo.sh` is never skipped — it is the full-stack contract.
7. Irreversible or ambiguous decisions go to `ask_user` with concrete options, not a guess.

## Mapping to the Existing Framework

These agents are specializations of the shipped `BaseAgent` (`bantu_os/agents/base_agent.py`)
and are orchestrated by `AgentManager` (`bantu_os/agents/agent_manager.py`), which already
provides the tool registry, `_execute_tool_call`, sub-agent dispatch, and a mailbox. A
maintenance run is itself a goal the `IntentKernel` can plan: each agent's `process()` wraps
one verification domain, and the kernel's confirmation gate covers any destructive step
(e.g. a `git reset` or a service that sends a real message).
