# AI Agent Team Design for Bantu-OS

## Overview

This document defines a team of specialized AI agents that can continuously maintain, evolve, and verify the Bantu-OS codebase. The agent team follows the workflow in `AGENTS.md` and ensures all gates pass before any changes are committed.

## Agent Specializations

### 1. `monitor-agent` — Test & Integration Guardian
**Responsibilities:**
- Run `python -m pytest tests/ -v` and `cd shell && cargo test --lib --tests` on every change
- Run `bash scripts/demo.sh` and verify all checks pass
- Monitor test warnings and flag regressions
- Track gate status (Python tests, Rust tests, C compilation, Ruff, Black, demo)
- Alert on failures before they compound

**Key Methods:**
- `run_full_test_suite()` — executes all verification gates
- `check_demo_script()` — runs demo and captures status
- `analyze_test_warnings()` — categorizes pytest warnings by severity
- `report_gate_status()` — outputs current gate state

**Triggers:** After any code change, before PR submission

---

### 2. `code-review-agent` — Structural Quality Guardian
**Responsibilities:**
- Enforce the code review skill rules from `code-review/SKILL.md`
- Ensure no file exceeds 1,000 lines (split by domain boundaries)
- Reject ad-hoc `if` branches and boolean mode flags
- Challenge every new class/wrapper/hook: "what breaks if deleted?"
- Enforce structural simplicity — normalize data at boundaries
- Verify cross-boundary agreement (caller ↔ callee, client ↔ API)
- Check blast radius via grepping callers/consumers

**Key Methods:**
- `review_file(filepath)` — structural analysis of a file
- `check_boundaries(changed_file)` — cross-boundary impact analysis
- `simplify_deslop(code)` — identify removable code/comments
- `verify_return_shapes()` — ensure signature consistency

**Triggers:** On every file modification; as pre-commit hook

---

### 3. `intent-kernel-agent` — Goal Execution Specialist
**Responsibilities:**
- Maintain and evolve the Intent Kernel (`bantu_os/core/intent/`)
- Ensure goal decomposition, tree walking, retry engine, and confirmation gate work correctly
- Manage confirmation gate protocols and user approvals
- Handle streaming frames and clarification paths
- Integrate with LLM managers for planning

**Key Methods:**
- `test_intent_flow(goal_text)` — verify intent kernel processes a goal
- `verify_confirmation_gate(node)` — test confirmation requirements
- `test_retry_engine(failing_node)` — verify retry logic
- `validate_goal_tree(tree)` — check goal tree structure integrity

**Triggers:** When intent kernel changes; when new tools are added

---

### 4. `service-agent` — Service Manager & Router
**Responsibilities:**
- Maintain all Python services in `bantu_os/services/`
- Ensure file, process, network, hardware, IoT, messaging, fintech, crypto services
- Manage tool registration in kernel and agent manager
- Handle credential gating and permission checks
- Keep Phase 2/3 service integrations working

**Key Methods:**
- `verify_service(service_name, method)` — test a service method
- `check_credential_gating(service_name)` — verify permission requirements
- `register_tool_in_kernel(service, name)` — wire service to kernel
- `test_service_end_to_end(service_name)` — full integration test

**Triggers:** When services are added/modified; when tool registry changes

---

### 5. `socket-protocol-agent` — IPC Bridge Guardian
**Responsibilities:**
- Maintain Unix socket (`/tmp/bantu.sock`) and TCP (`127.0.0.1:18792`) protocol
- Ensure Rust shell ↔ Python kernel communication works
- Handle confirmation round-trips (`confirm` cmd + `confirmation_required` frame)
- Manage streaming intent protocol frames
- Test socket server startup and shutdown

**Key Methods:**
- `test_socket_communication()` — send/receive JSON lines over socket
- `test_confirmation_roundtrip()` — approve/skip/abort flow
- `test_intent_streaming()` — streaming goal execution
- `verify_protocol_versions()` — check backward compatibility

**Triggers:** When socket server or shell changes; before demo script runs

---

### 6. `test-suite-agent` — Regression Guardian
**Responsibilities:**
- Maintain and expand test coverage
- Ensure `python -m pytest tests/ -v` passes (384 passed, 4 skipped, 16 warnings)
- Ensure `cargo test --lib --tests` passes (13 library + 13 binary + 4 integration)
- Ensure C compilation passes with `-Wall -Wextra -Werror`
- Ensure Ruff and Black pass
- Track warning categories and prevent new ones

**Key Methods:**
- `run_python_tests()` — execute and report test results
- `run_rust_tests()` — execute and report cargo test results
- `check_compilation()` — verify C build with strict flags
- `verify_linting()` — ruff check + black check
- `track_warnings()` — catalog pytest warnings by category

**Triggers:** Daily/on every change; minimum before PR merge

---

### 7. `documentation-agent` — Spec Keeper
**Responsibilities:**
- Keep `STATUS.md` updated as single source of truth
- Ensure `AGENTS.md` workflow is followed
- Update `SPEC.md` when architecture changes
- Maintain `docs/INTENT_KERNEL.md` companion doc
- Keep roadmap items current

**Key Methods:**
- `update_status_doc()` — reflect current project state
- `verify_workflow_compliance()` — check AGENTS.md rules followed
- `update_roadmap()` — mark completed/pending items
- `validate_consistency()` — check docs match code

**Triggers:** After significant changes; monthly review

---

## Agent Workflow & Sequence

### Daily Maintenance Cycle

```
1. monitor-agent: run_full_test_suite()
   └─ If any gate fails → stop, report, block PR

2. code-review-agent: review_all_changed_files()
   └─ If structural issues found → fix or flag

3. intent-kernel-agent: verify_intent_integrity()
   └─ If intent kernel broken → revert/fix

4. service-agent: check_service_registration()
   └─ If services miswired → fix tool registry

5. socket-protocol-agent: test_protocol_health()
   └─ If socket broken → fix IPC

6. test-suite-agent: catalog_warnings/verify_coverage()
   └─ If warnings new or coverage dropped → investigate

7. documentation-agent: update_status_doc()
   └─ If STATUS.md out of date → update
```

### PR Submission Checklist (mandatory)

- [ ] `python -m pytest tests/ -v` — ALL pass
- [ ] `cd shell && cargo test --lib --tests` — ALL pass
- [ ] `cd init && make clean && make` — C compilation OK
- [ ] `python3 -m ruff check bantu_os/ tests/` — pass
- [ ] `python3 -m black --check bantu_os/ tests/` — pass
- [ ] `bash scripts/demo.sh` — full stack green
- [ ] STATUS.md updated (last edited timestamp)
- [ ] No ChromaDB/runtime files, coverage output, Rust targets, or compiled binaries committed
- [ ] Commit follows convention: `feat(scope): description` or `fix(scope): description`

### Cross-Agent Safety Rules

1. **Never modify STATUS.md concurrently** — only documentation-agent does this
2. **Never bypass test gates** — monitor-agent must report all failures
3. **Never add code without review** — code-review-agent must sign off on structural changes
4. **Never wire new tool without service-agent verification** — tool registration must be validated
5. **Never break socket protocol** — socket-protocol-agent must approve IPC changes
6. **Never skip demo.sh** — monitor-agent must verify it stays green

## Agent Coordination

Agents communicate via:
- Shared `STATUS.md` for state
- Git commit messages for change logging
- Structured tool calls for task execution
- `ask_user` for decisions requiring human input

Each agent owns its domain but must respect the workflow gates defined in `AGENTS.md`. The `monitor-agent` is the final gate before any change is considered complete.
