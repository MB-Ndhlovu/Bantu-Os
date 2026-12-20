# Bantu-OS AI Shell

## Overview

The Bantu-OS shell (Layer 2) replaces bash as the primary interface. It provides an interactive REPL that understands natural-language and short command aliases (`list files`, `show running processes`), dispatches them to built-in tools, runs everything else through a real `sh -c` fallback, and talks to the Python AI engine over a Unix socket.

## Architecture

```
┌─────────────────────────────────────┐
│           User Input                │
│    "list files in /home"            │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│          REPL Loop                  │
│  Read → Parse → Execute → Loop      │
│  (rustyline: history, Tab, Ctrl+C)  │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│   Shell commands / AI mode / JSON   │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│         Parser (parser.rs)          │
│   Natural language → ToolCall       │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│      Tool Registry (tools.rs)       │
│   ToolCall → system command         │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│  `sh -c` fallback for anything the  │
│  parser does not map / does not     │
│  know                               │
└──────────────┬──────────────────────┘
               ▼
┌─────────────────────────────────────┐
│        Python AI Engine             │
│      (IPC: Unix socket)             │
└─────────────────────────────────────┘
```

## Components

### main.rs

- Interactive REPL on a terminal (rustyline line editor); falls back to a plain `stdin` loop if readline cannot start, and to a no-prompt line reader when stdin is not a terminal (pipes, scripts).
- `Session` (see `session.rs`) tracks login state so the prompt can show it.
- Signal handling: Ctrl+C clears the current line and keeps the shell alive (see [Keys and interruption](#keys-and-interruption)).
- Shell commands (`help`, `clear`, `status`, `login`, `logout`, `whoami`, `ai …`, `exit`/`quit`) are handled in `process_input()` before the parser runs; anything else goes to AI mode when active, else to the parser.
- A line that starts with `{` is sent to the kernel verbatim as a raw JSON command and the response is printed.

### session.rs

Login state (`Option<String>`) and the prompt string.

### parser.rs

Converts input into a structured `ToolCall`:

```rust
pub struct ToolCall {
    pub tool: String,     // e.g., "ls", "cat", "ps"
    pub args: Vec<String>,
    pub raw: String,      // original input
}
```

The first word is matched against aliases (`list`/`ls` → `ls`, `read`/`view`/`cat` → `cat`, `show …` → `ls`/`cat`/`ps`, `where am i` → `pwd`, `where is X` → `grep`, etc.). Double-quoted text is treated as data, not shell syntax.

Input that is **not** a built-in tool — an unknown first word (`git status`, `cargo test`) — or that uses **shell syntax** (any unquoted `| & ; > < $ \` * ? ( )` or newline) is rejected by the parser and handed to the `sh -c` fallback.

### tools.rs

`ToolRegistry` manages the built-in tools: `ls`, `cat` (also `readfile`), `ps`, `pwd`, `whoami`, `cd`, `mkdir`, `rm`, `cp`, `mv`, `grep`, `kill`, `write`, `run`, `help`. Each tool runs the corresponding system command, capturing stdout and stderr.

`ToolError` has three variants (`ExecutionFailed`, `NotFound`, `InvalidArgs`) and prints only the human-readable message — the underlying command's stderr, or a short line such as `Expected file path`, `Expected source and destination`, `Expected PID`. The shell shows it as `Error: <message>`, so failures read as `Error: cat: no such file or directory`, never as a debug dump.

### completion.rs

rustyline helper that backs Tab completion (see [Tab completion](#tab-completion)).

## Commands

### Prompt

The prompt shows the mode and the login state:

```
bantu[not logged in]>            # shell mode, no login
bantu[alice]>                    # shell mode, logged in as alice
bantu-ai[not logged in]>         # AI mode, no login
bantu-ai[alice]>                 # AI mode, logged in as alice
```

The login state comes from the kernel: `login <name>` sets it when the kernel accepts the login, `logout` clears it, and `whoami` re-syncs it with the kernel's view of the session.

### Shell commands

| Command | Behaviour |
|---|---|
| `help` | List shell commands, built-in tools and quick tips |
| `clear` | Clear the screen |
| `status` | Show the kernel socket path and whether it exists, AI mode state, and the history file |
| `ai` | Print usage (`ai <message>` or `ai on`) |
| `ai on` | Persistent goal mode: every line is sent to the AI |
| `ai off` | Return to shell mode |
| `ai <message>` | One-shot AI request (goal mode is set by `ai on`) |
| `login <name>` | Log in through the kernel; the prompt shows the user on success |
| `logout` | Log out through the kernel; the prompt returns to `not logged in` |
| `whoami` | Ask the kernel who is logged in and re-sync the prompt |
| `exit`, `quit` | Say goodbye and exit |
| `{ … }` | Raw JSON line sent to the kernel as-is |

The kernel commands the shell sends are `{"cmd": "login", "username": …}`, `{"cmd": "logout"}`, `{"cmd": "whoami"}`, `{"cmd": "intent", "text": …, "stream": true}` and `{"cmd": "confirm", …}`. The kernel can also be driven by hand with `ai`, `tool` or `ping` payloads (see the protocol section below and `bantu_os/core/socket_server.py`).

### Built-in tools and the `sh -c` fallback

A line runs as a built-in tool when the parser maps it and the registry implements it. Otherwise — the parser does not recognise the command, the line uses shell syntax, or the mapped tool is not registered — the whole line is run with `sh -c <line>`, so `git status`, `ls | head`, `echo hi > /tmp/out` and globs all work as in a normal shell.

The fallback prints stdout on success (nothing if stdout is empty). On failure it prints the command's stderr, or `Command exited with code <n>` when stderr is empty; if `sh` itself cannot be started it prints `Could not execute: <error>`.

### Tool error messages

Errors from built-in tools are shown as `Error: <message>` using the readable message described in `tools.rs`. A missing argument gives, for example, `Error: Expected file path`; a failing system command gives its stderr (`Error: cat: /nope: No such file or directory`). Additionally:

| Command | Success output |
|---|---|
| `mkdir <path>` | `Created directory: <path>` |
| `rm <path>` | `Removed: <path>` |
| `cp <src> <dst>` | `Copied <src> to <dst>` |
| `mv <src> <dst>` | `Moved <src> to <dst>` |
| `kill <pid>` | `Killed process <pid>` |
| `write <content> <path>` | `Wrote to <path>` |

## AI mode

`ai <message>` (or any line while AI mode is on via `ai on`) sends `{"cmd": "intent", "text": "<message>", "stream": true}` over the kernel socket and prints the streamed frames:

| Frame `type` | Printed as |
|---|---|
| `goal_update` | `> <message>` |
| `clarification_needed` | the question, then back to the prompt |
| `confirmation_required` | the confirmation prompt (below) |
| `goal_complete` | the summary on its own line |
| `goal_failed`, `plan_failed` | `Goal failed: <error>` |

If the socket is missing the shell prints `AI unavailable: socket connection failed (…)` and the hint `Hint: Run ./start.sh to start the Python kernel server`.

### AI confirmation choices

Before a risky step the kernel sends `confirmation_required` with `step_id`, `description` and `impact`. The shell prints:

```
⚠  Confirmation required: <description>
   Impact: <impact>
   [Y] Approve   [S] Skip   [A] Abort   [?] Explain
   Your choice [y/s/a/?]:
```

- Accepted answers: `y`/`yes` (approve), `s`/`skip`, `a`/`abort`, `?`/`explain` (case-insensitive).
- Each accepted answer is echoed back as `-> Approved.`, `-> Skipped.`, `-> Aborted.` or `-> Explanation requested.` and the decision (`approve`, `skip`, `abort`, `explain`) is sent to the kernel in `{"cmd": "confirm", "step_id": …, "decision": …}`.
- An empty line or an unrecognised answer prints what is wrong (`No choice entered — please answer y (approve), s (skip), a (abort) or ? (explain).` / `'<answer>' is not a choice — …`) and asks again.
- End of input prints `End of input — aborting.` and Ctrl+C prints `Cancelled — aborting.`; both count as `abort` and send that decision.

## Keys and interruption

- **Ctrl+C** at the prompt clears the current line and prints `(line cleared — use 'exit' or 'quit' to exit)`; the shell stays up. A `sh -c` child still receives the signal and stops normally. Pressing Ctrl+C while a confirmation is waiting aborts the action as described above.
- **Ctrl+D** (end of input) prints `Goodbye from Bantu-OS.` and exits.
- **Up / Down arrows** walk the command history.

### History

History is loaded from and saved to `bantu_os_data/shell_history.txt` (relative to the shell's working directory), one entry per non-empty line. `status` shows the history path. Piped input (`not a terminal`) is not recorded in the history file.

### Tab completion

- **First word:** completes shell commands (`ai`, `clear`, `exit`, `help`, `login`, `logout`, `quit`, `status`, `whoami`) and the registered tool names.
- **`ai` followed by the first argument:** prefers the subcommands `on` and `off`.
- **Anywhere else:** completes file paths relative to the shell's current directory, case-sensitively. Directories complete with a trailing `/` so Tab can continue into them; files complete with a trailing space. Hidden files (leading `.`) only appear when the prefix itself starts with `.`. `~/` is expanded to `$HOME`. If nothing matches in `ai <arg>`, completion falls back to file paths.

### Non-interactive input

When stdin is not a terminal the shell reads one line at a time (so an AI confirmation can read its answer from the same stdin), skips empty lines, treats `exit`/`quit` as end of input, and prints no prompt. It prints the same command output and errors, including AI confirmation prompts.

## Adding New Tools

1. Add to `tools.rs` `register_default_tools()`:

```rust
Tool {
    name: "mytool".to_string(),
    description: "Does something".to_string(),
    args: vec!["arg1".to_string()],
}
```

2. Add execution handler:

```rust
fn execute_mytool(&self, args: &[String]) -> Result<String, ToolError> {
    // implementation — return ToolError::InvalidArgs("Expected …") for bad input
}
```

3. Add match arm in `execute()`:

```rust
"mytool" => self.execute_mytool(args),
```

4. Add the name to `KNOWN_TOOLS` in `parser.rs` if the parser should route to it directly; otherwise the line reaches it through the registry by name and any unknown command still hits the `sh -c` fallback. The shell's `help` output and Tab completion pick the tool up from the registry automatically.

## IPC with Python AI Engine

The shell connects to the Python kernel over a Unix socket. Its path comes from `BANTU_SOCK_PATH`, defaulting to `/tmp/bantu.sock`.

**Message protocol** (one JSON object per line):

```json
// Shell → Kernel (AI request, streaming)
{"cmd": "intent", "text": "list files in /home", "stream": true}

// Kernel → Shell frames
{"type": "goal_update", "message": "…"}
{"type": "confirmation_required", "step_id": "s1", "description": "…", "impact": "…"}
{"type": "goal_complete", "summary": "…"}
{"type": "goal_failed", "error": "…"}
{"type": "clarification_needed", "question": "…"}

// Shell → Kernel (reply to a confirmation)
{"cmd": "confirm", "step_id": "s1", "decision": "approve"}

// Shell → Kernel (session)
{"cmd": "login", "username": "alice"}
{"cmd": "logout"}
{"cmd": "whoami"}

// Kernel → Shell (single response)
{"ok": true, "result": "…"}
{"ok": false, "error": "…"}
```

The shell also accepts any raw JSON line starting with `{` and sends it unchanged, printing `result` (formatted: strings as-is, anything else pretty-printed, null as `(no response)`) or `Error: <error>`.

Other commands the kernel accepts from other clients (for example `{"cmd": "ai", "text": "hello"}`, `{"cmd": "tool", "tool": "file", "method": "read", "args": {"path": "/tmp/test.txt"}}`, `{"cmd": "ping"}`) are documented at the top of `bantu_os/core/socket_server.py`; the shell itself uses the messages above.

TCP transport is not implemented in the shell yet.

## Running

```bash
cd shell
cargo build --release
./target/release/bantu
```

## Testing

```bash
cargo test
```
