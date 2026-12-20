//! Bantu-OS Shell — AI REPL
//! Layer 2: Rust shell connecting to Layer 3 Python AI engine.

use bantu_shell::completion::CommandCompleter;
use bantu_shell::session::{self, Session};
use rustyline::error::ReadlineError;
use rustyline::history::DefaultHistory;
use rustyline::Editor;
use std::io::{self, Write};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};

mod parser;
mod tools;

const HISTORY_FILE: &str = "bantu_os_data/shell_history.txt";
const DEFAULT_SOCKET_PATH: &str = "/tmp/bantu.sock";

static AI_MODE: AtomicBool = AtomicBool::new(false);
/// Set by the SIGINT handler installed in `install_sigint_handler`.
static INTERRUPTED: AtomicBool = AtomicBool::new(false);

extern "C" fn handle_sigint(_signal: libc::c_int) {
    INTERRUPTED.store(true, Ordering::SeqCst);
}

/// Catch Ctrl+C in the shell process itself.
///
/// Child processes still get the default action: a handled signal is reset to
/// `SIG_DFL` on `exec`, so `sh -c` commands still die on Ctrl+C while the REPL
/// survives and just clears the current line.
fn install_sigint_handler() {
    unsafe {
        libc::signal(libc::SIGINT, handle_sigint as libc::sighandler_t);
    }
}

/// Printed after Ctrl+C: the line is discarded, the shell stays up.
fn report_interrupt() {
    INTERRUPTED.store(false, Ordering::SeqCst);
    println!();
    println!("(line cleared — use 'exit' or 'quit' to exit)");
}

fn socket_path() -> std::path::PathBuf {
    std::env::var_os("BANTU_SOCK_PATH")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| std::path::PathBuf::from(DEFAULT_SOCKET_PATH))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    println!(
        "Bantu-OS Shell v{} — AI-powered REPL",
        env!("CARGO_PKG_VERSION")
    );
    println!("Type 'help' for commands, or chat naturally with the AI.\n");
    install_sigint_handler();

    let mut session = Session::new();

    if !atty::is(atty::Stream::Stdin) {
        let registry = tools::ToolRegistry::new();
        check_kernel_status();
        // Read one line at a time so stdin is not locked while a command runs:
        // an AI confirmation prompt reads the next line from the same stdin.
        loop {
            let mut line = String::new();
            match std::io::stdin().read_line(&mut line) {
                Ok(0) | Err(_) => break,
                Ok(_) => {}
            }
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            if trimmed == "exit" || trimmed == "quit" {
                break;
            }
            if let Some(msg) = process_input(trimmed, &registry, &mut session) {
                println!("{}", msg);
            }
        }
        return Ok(());
    }

    let registry = tools::ToolRegistry::new();
    let mut editor = match setup_editor(&registry) {
        Ok(ed) => ed,
        Err(e) => {
            eprintln!("[shell] readline error: {} — using basic mode", e);
            run_simple_loop(&registry, &mut session);
            return Ok(());
        }
    };

    check_kernel_status();

    loop {
        let prompt = session::prompt(AI_MODE.load(Ordering::SeqCst), session.user());

        let readline = editor.readline(&prompt);
        match readline {
            Ok(line) => {
                INTERRUPTED.store(false, Ordering::SeqCst);
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let _ = editor.add_history_entry(line.as_str());
                save_history(&mut editor);
                if let Some(msg) = process_input(trimmed, &registry, &mut session) {
                    println!("{}", msg);
                }
            }
            Err(ReadlineError::Interrupted) => {
                report_interrupt();
                continue;
            }
            Err(ReadlineError::Eof) => {
                println!("Goodbye from Bantu-OS.");
                break;
            }
            Err(e) => {
                // A terminal that cannot be put in raw mode delivers Ctrl+C as a
                // real SIGINT, which interrupts the read. Keep the shell alive.
                if INTERRUPTED.swap(false, Ordering::SeqCst) {
                    report_interrupt();
                    continue;
                }
                eprintln!("Error: {}", e);
                break;
            }
        }
    }

    Ok(())
}

fn setup_editor(
    registry: &tools::ToolRegistry,
) -> rustyline::Result<Editor<CommandCompleter, DefaultHistory>> {
    let mut editor = Editor::new()?;
    editor.set_helper(Some(CommandCompleter::new(shell_commands(registry))));
    let history_path = std::path::Path::new(HISTORY_FILE);
    let _ = editor.load_history(history_path);
    Ok(editor)
}

fn save_history(editor: &mut Editor<CommandCompleter, DefaultHistory>) {
    let history_path = std::path::Path::new(HISTORY_FILE);
    if let Some(parent) = history_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = editor.save_history(history_path);
}

fn shell_commands(registry: &tools::ToolRegistry) -> Vec<String> {
    let mut commands = vec![
        "ai", "clear", "exit", "help", "login", "logout", "quit", "status", "whoami",
    ]
    .into_iter()
    .map(String::from)
    .collect::<Vec<_>>();
    commands.extend(
        registry
            .list_tools()
            .into_iter()
            .map(|tool| tool.name.clone()),
    );
    commands.sort();
    commands.dedup();
    commands
}

fn run_simple_loop(registry: &tools::ToolRegistry, session: &mut Session) {
    let stdin = io::stdin();
    loop {
        let prompt = session::prompt(AI_MODE.load(Ordering::SeqCst), session.user());
        print!("{}", prompt);
        let _ = io::stdout().flush();
        let mut line = String::new();
        match stdin.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) if INTERRUPTED.swap(false, Ordering::SeqCst) => {
                report_interrupt();
                continue;
            }
            Err(_) => break,
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Some(msg) = process_input(trimmed, registry, session) {
            println!("{}", msg);
        }
    }
}

fn process_input(
    input: &str,
    registry: &tools::ToolRegistry,
    session: &mut Session,
) -> Option<String> {
    let trimmed = input.trim();

    if trimmed.starts_with('{') {
        return Some(handle_raw_json(trimmed));
    }

    match trimmed {
        "exit" | "quit" => {
            println!("Goodbye from Bantu-OS.");
            std::process::exit(0);
        }
        "help" => return Some(get_shell_help()),
        "clear" => {
            print!("\x1b[2J\x1b[H");
            std::io::stdout().flush().ok();
            return None;
        }
        "ai" => {
            return Some(
                "Usage: ai <your message>. Or type 'ai on' for persistent goal mode.".to_string(),
            )
        }
        "ai on" => {
            AI_MODE.store(true, Ordering::SeqCst);
            return Some("AI mode enabled. Speak your goal naturally or type 'ai off' to return to shell mode.".to_string());
        }
        "ai off" => {
            AI_MODE.store(false, Ordering::SeqCst);
            return Some("Shell mode restored.".to_string());
        }
        "status" => return Some(get_status()),
        _ if trimmed.starts_with("login ") => {
            let username = trimmed.strip_prefix("login ").unwrap().trim();
            if username.is_empty() {
                return Some("Usage: login <username>".to_string());
            }
            let cmd = serde_json::json!({"cmd": "login", "username": username});
            let response = send_kernel_cmd_value(&serde_json::to_string(&cmd).unwrap())?;
            if response["ok"].as_bool() == Some(true) {
                let name = response["username"]
                    .as_str()
                    .unwrap_or(username)
                    .to_string();
                session.login(name);
            }
            return Some(format_kernel_response(&response));
        }
        "logout" => {
            let cmd = serde_json::json!({"cmd": "logout"});
            let response = send_kernel_cmd_value(&serde_json::to_string(&cmd).unwrap())?;
            if response["ok"].as_bool() == Some(true) {
                session.logout();
            }
            return Some(format_kernel_response(&response));
        }
        "whoami" => {
            let cmd = serde_json::json!({"cmd": "whoami"});
            let response = send_kernel_cmd_value(&serde_json::to_string(&cmd).unwrap())?;
            if response["ok"].as_bool() == Some(true) {
                // Keep the prompt in sync with the kernel's view of the session.
                match response["username"].as_str() {
                    Some(name) => session.login(name),
                    None => session.logout(),
                }
            }
            return Some(format_kernel_response(&response));
        }
        _ => {}
    }

    if !AI_MODE.load(Ordering::SeqCst) && trimmed.starts_with("ai ") {
        handle_ai_input(trimmed);
        return None;
    }

    if AI_MODE.load(Ordering::SeqCst) {
        handle_ai_input(trimmed);
        return None;
    }

    match parser::parse(trimmed) {
        Ok(call) => match registry.execute(&call.tool, &call.args) {
            Ok(output) => {
                if output.is_empty() {
                    None
                } else {
                    Some(output)
                }
            }
            // A parser-mapped tool with no registry entry is not built in —
            // let the real shell try it before reporting anything.
            Err(tools::ToolError::NotFound(_)) => run_shell_fallback(trimmed),
            Err(e) => Some(format!("Error: {}", e)),
        },
        // Not a built-in tool (or shell syntax): run it through `sh -c`.
        Err(_) => run_shell_fallback(trimmed),
    }
}

/// Execute a line the parser could not map to a built-in tool.
fn run_shell_fallback(trimmed: &str) -> Option<String> {
    let output = Command::new("sh")
        .arg("-c")
        .arg(trimmed)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output();
    match output {
        Ok(out) => {
            if out.status.success() {
                let stdout = String::from_utf8_lossy(&out.stdout);
                if stdout.is_empty() {
                    None
                } else {
                    Some(stdout.to_string())
                }
            } else {
                let stderr = String::from_utf8_lossy(&out.stderr);
                if stderr.is_empty() {
                    Some(format!(
                        "Command exited with code {}",
                        out.status.code().unwrap_or(1)
                    ))
                } else {
                    Some(stderr.to_string())
                }
            }
        }
        Err(e) => Some(format!("Could not execute: {}", e)),
    }
}

/// What the user picked at an AI confirmation prompt.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ConfirmChoice {
    Approve,
    Skip,
    Abort,
    Explain,
}

impl ConfirmChoice {
    /// Accept the single-letter shortcuts and their spelled-out forms.
    fn parse(input: &str) -> Option<Self> {
        match input.trim().to_lowercase().as_str() {
            "y" | "yes" => Some(Self::Approve),
            "s" | "skip" => Some(Self::Skip),
            "a" | "abort" => Some(Self::Abort),
            "?" | "explain" => Some(Self::Explain),
            _ => None,
        }
    }

    /// Decision sent to the kernel in the `confirm` message.
    fn decision(self) -> &'static str {
        match self {
            Self::Approve => "approve",
            Self::Skip => "skip",
            Self::Abort => "abort",
            Self::Explain => "explain",
        }
    }

    /// Printed back to the user once the answer is accepted.
    fn confirmation_line(self) -> &'static str {
        match self {
            Self::Approve => "   -> Approved.",
            Self::Skip => "   -> Skipped.",
            Self::Abort => "   -> Aborted.",
            Self::Explain => "   -> Explanation requested.",
        }
    }
}

/// Prompt shown before each confirmation answer.
const CONFIRM_PROMPT: &str = "   Your choice [y/s/a/?]: ";

/// Keep asking until the user gives a valid choice.
///
/// `next_line` returns `Ok(Some(line))` for an answer, `Ok(None)` for end of
/// input and `Err(Interrupted)` for Ctrl+C. Both end-of-input and Ctrl+C count
/// as aborting the action; any other read error is returned to the caller.
fn read_confirmation_choice<F, W>(mut next_line: F, out: &mut W) -> io::Result<ConfirmChoice>
where
    F: FnMut() -> io::Result<Option<String>>,
    W: Write,
{
    loop {
        write!(out, "{}", CONFIRM_PROMPT)?;
        out.flush()?;
        match next_line() {
            Ok(Some(line)) => {
                if let Some(choice) = ConfirmChoice::parse(&line) {
                    writeln!(out, "{}", choice.confirmation_line())?;
                    out.flush()?;
                    return Ok(choice);
                }
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    writeln!(
                        out,
                        "   No choice entered — please answer y (approve), s (skip), a (abort) or ? (explain)."
                    )?;
                } else {
                    writeln!(
                        out,
                        "   '{}' is not a choice — please answer y (approve), s (skip), a (abort) or ? (explain).",
                        trimmed
                    )?;
                }
                out.flush()?;
            }
            Ok(None) => {
                writeln!(out)?;
                writeln!(out, "   End of input — aborting.")?;
                out.flush()?;
                return Ok(ConfirmChoice::Abort);
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {
                writeln!(out)?;
                writeln!(out, "   Cancelled — aborting.")?;
                out.flush()?;
                return Ok(ConfirmChoice::Abort);
            }
            Err(e) => return Err(e),
        }
    }
}

/// SIGINT handler used while a confirmation answer is being read: record the
/// interrupt so the prompt can stop waiting for an answer.
extern "C" fn handle_sigint_prompt(_signal: libc::c_int) {
    INTERRUPTED.store(true, Ordering::SeqCst);
}

/// Installs `handle_sigint_prompt` for as long as it lives, then puts back
/// whatever handler was there before.
///
/// The REPL's editor installs its own SIGINT handler, so the prompt must save
/// and restore the current one rather than relying on the shell's startup
/// handler. No SA_RESTART: a blocking `poll` returns EINTR on Ctrl+C.
struct PromptSigintGuard {
    previous: libc::sigaction,
    installed: bool,
}

impl PromptSigintGuard {
    fn install() -> Self {
        unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = handle_sigint_prompt as *const () as libc::sighandler_t;
            libc::sigemptyset(&mut action.sa_mask);
            action.sa_flags = 0;
            let mut previous: libc::sigaction = std::mem::zeroed();
            let installed = libc::sigaction(libc::SIGINT, &action, &mut previous) == 0;
            Self {
                previous,
                installed,
            }
        }
    }
}

impl Drop for PromptSigintGuard {
    fn drop(&mut self) {
        if self.installed {
            unsafe {
                libc::sigaction(libc::SIGINT, &self.previous, std::ptr::null_mut());
            }
        }
    }
}

/// Read one line of the confirmation answer from stdin.
///
/// On a terminal the wait goes through `poll(2)` with a prompt-scoped SIGINT
/// handler, so Ctrl+C stops the wait and is reported as
/// `ErrorKind::Interrupted`. End of input is `Ok(None)`. Piped stdin has no
/// Ctrl+C to catch, so `read_line` is used and its EOF is `Ok(None)`.
fn read_confirmation_answer() -> io::Result<Option<String>> {
    if !atty::is(atty::Stream::Stdin) {
        let mut line = String::new();
        return match io::stdin().read_line(&mut line) {
            Ok(0) => Ok(None),
            Ok(_) => Ok(Some(line)),
            Err(e) => Err(e),
        };
    }

    use std::os::unix::io::AsRawFd;
    let stdin = io::stdin();
    let fd = stdin.as_raw_fd();
    let mut bytes: Vec<u8> = Vec::new();
    INTERRUPTED.store(false, Ordering::SeqCst);
    let _sigint_guard = PromptSigintGuard::install();
    loop {
        if INTERRUPTED.swap(false, Ordering::SeqCst) {
            return Err(io::Error::new(io::ErrorKind::Interrupted, "Ctrl+C"));
        }
        let mut fds = libc::pollfd {
            fd,
            events: libc::POLLIN,
            revents: 0,
        };
        let ready = unsafe { libc::poll(&mut fds, 1, 200) };
        if ready < 0 {
            let err = io::Error::last_os_error();
            if err.kind() == io::ErrorKind::Interrupted {
                continue; // SIGINT: re-check the flag at the top of the loop
            }
            return Err(err);
        }
        if ready == 0 {
            continue;
        }
        if INTERRUPTED.swap(false, Ordering::SeqCst) {
            return Err(io::Error::new(io::ErrorKind::Interrupted, "Ctrl+C"));
        }
        let mut chunk = [0u8; 256];
        let n = unsafe { libc::read(fd, chunk.as_mut_ptr().cast(), chunk.len()) };
        if n < 0 {
            let err = io::Error::last_os_error();
            if matches!(
                err.kind(),
                io::ErrorKind::Interrupted | io::ErrorKind::WouldBlock
            ) {
                continue;
            }
            return Err(err);
        }
        if n == 0 {
            if bytes.is_empty() {
                return Ok(None);
            }
            break;
        }
        let chunk = &chunk[..n as usize];
        if let Some(end) = chunk.iter().position(|&b| b == b'\n') {
            bytes.extend_from_slice(&chunk[..=end]);
            break;
        }
        bytes.extend_from_slice(chunk);
    }
    Ok(Some(String::from_utf8_lossy(&bytes).into_owned()))
}

fn handle_ai_input(input: &str) {
    let query = input.strip_prefix("ai ").map(str::trim).unwrap_or(input);
    if query.is_empty() {
        println!("Usage: ai <your message>");
        return;
    }

    let mut sock = match std::os::unix::net::UnixStream::connect(socket_path()) {
        Ok(s) => s,
        Err(e) => {
            println!("AI unavailable: socket connection failed ({})", e);
            println!("Hint: Run ./start.sh to start the Python kernel server");
            return;
        }
    };
    let request = serde_json::json!({"cmd": "intent", "text": query, "stream": true});
    let msg = serde_json::to_string(&request).unwrap();
    if let Err(e) = sock
        .write_all(msg.as_bytes())
        .and_then(|_| sock.write_all(b"\n"))
    {
        println!("AI unavailable: write failed ({})", e);
        return;
    }
    // After sending the request, take a separate read-only view of the socket
    // for streaming responses. The original `sock` keeps write access so we can
    // answer confirmation prompts on the same connection.
    let read_stream = sock.try_clone().expect("clone socket for read half");
    let reader = std::io::BufReader::new(read_stream);
    use std::io::BufRead;
    let mut lines = reader.lines();
    loop {
        let line = match lines.next() {
            Some(Ok(l)) => l,
            Some(Err(e)) => {
                eprintln!("AI read error: {}", e);
                break;
            }
            None => break,
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp: serde_json::Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(_) => continue,
        };
        let kind = resp["type"].as_str().unwrap_or("");
        match kind {
            "clarification_needed" => {
                println!(
                    "{}",
                    resp["question"].as_str().unwrap_or("Could you clarify?")
                );
                break;
            }
            "goal_update" => {
                if let Some(msg) = resp["message"].as_str() {
                    if !msg.is_empty() {
                        println!("> {}", msg);
                    }
                }
            }
            "confirmation_required" => {
                let step_id = resp["step_id"].as_str().unwrap_or("").to_string();
                let description = resp["description"].as_str().unwrap_or("(action)");
                let impact = resp["impact"].as_str().unwrap_or("");
                println!("\n⚠  Confirmation required: {}", description);
                if !impact.is_empty() {
                    println!("   Impact: {}", impact);
                }
                println!("   [Y] Approve   [S] Skip   [A] Abort   [?] Explain");
                let stdout = io::stdout();
                let choice = match read_confirmation_choice(
                    read_confirmation_answer,
                    &mut stdout.lock(),
                ) {
                    Ok(choice) => choice,
                    Err(e) => {
                        println!("Failed to read confirmation: {}", e);
                        ConfirmChoice::Abort
                    }
                };
                let reply = serde_json::json!({
                    "cmd": "confirm",
                    "step_id": step_id,
                    "decision": choice.decision(),
                });
                let payload = format!("{}\n", serde_json::to_string(&reply).unwrap());
                if let Err(e) = sock.write_all(payload.as_bytes()) {
                    println!("Failed to send confirmation: {}", e);
                    return;
                }
                let _ = io::stdout().flush();
            }
            "goal_complete" => {
                println!("\n{}", resp["summary"].as_str().unwrap_or(""));
                break;
            }
            "goal_failed" | "plan_failed" => {
                println!(
                    "Goal failed: {}",
                    resp["error"].as_str().unwrap_or("unknown")
                );
                break;
            }
            _ => {
                if resp["ok"].as_bool() == Some(true) {
                    println!("{}", resp["result"].as_str().unwrap_or("(no response)"));
                } else if let Some(err) = resp["error"].as_str() {
                    println!("AI error: {}", err);
                }
            }
        }
    }
}
fn handle_raw_json(json_input: &str) -> String {
    let mut sock = match std::os::unix::net::UnixStream::connect(socket_path()) {
        Ok(s) => s,
        Err(e) => {
            return format!("Socket error: {e}");
        }
    };

    let msg = json_input.to_string();
    if let Err(e) = sock
        .write_all(msg.as_bytes())
        .and_then(|_| sock.write_all(b"\n"))
    {
        return format!("Write error: {e}");
    }

    let mut response = String::new();
    use std::io::BufRead;
    let mut reader = std::io::BufReader::new(sock);
    match reader.read_line(&mut response) {
        Ok(_) => {}
        Err(e) => {
            return format!("Read error: {e}");
        }
    }

    if let Ok(resp) = serde_json::from_str::<serde_json::Value>(&response) {
        if resp["ok"].as_bool() == Some(true) {
            return format_json_value(&resp["result"]);
        } else {
            return format!("Error: {}", resp["error"].as_str().unwrap_or("unknown"));
        }
    }
    "Invalid response from kernel".to_string()
}

fn format_json_value(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::String(text) => text.clone(),
        serde_json::Value::Null => "(no response)".to_string(),
        _ => serde_json::to_string_pretty(value).unwrap_or_else(|_| value.to_string()),
    }
}

fn get_shell_help() -> String {
    let registry = tools::ToolRegistry::new();
    let mut help = String::from("Bantu-OS Shell — Available commands:\n\n");
    help.push_str("SHELL COMMANDS:\n");
    help.push_str("  help           Show this help\n");
    help.push_str("  clear          Clear screen\n");
    help.push_str("  status         Show kernel/socket status\n");
    help.push_str("  ai on / ai off Toggle AI mode\n");
    help.push_str("  login <name>   Login as a user (creates persistent session)\n");
    help.push_str("  logout         Logout and destroy session\n");
    help.push_str("  whoami         Show current user and session info\n");
    help.push_str("  exit / quit    Exit shell\n\n");
    help.push_str("SYSTEM TOOLS:\n");
    for tool in registry.list_tools() {
        help.push_str(&format!("  {:12} — {}\n", tool.name, tool.description));
    }
    help.push_str("\nQUICK TIPS:\n");
    help.push_str("  ai <message>   Ask the AI anything\n");
    help.push_str("  ai on          Persistent goal mode\n");
    help.push_str("  Up/Down arrows Navigate command history\n");
    help
}

fn send_kernel_cmd(json_cmd: &str) -> Option<String> {
    let response = send_kernel_cmd_value(json_cmd)?;
    Some(format_kernel_response(&response))
}

/// Send one command line to the kernel socket and return the parsed response.
/// Returns `None` (after printing why) when the kernel is unreachable.
fn send_kernel_cmd_value(json_cmd: &str) -> Option<serde_json::Value> {
    let mut sock = match std::os::unix::net::UnixStream::connect(socket_path()) {
        Ok(s) => s,
        Err(e) => {
            println!("AI unavailable: socket connection failed ({})", e);
            println!("Hint: Run ./start.sh to start the Python kernel server");
            return None;
        }
    };

    let msg = format!("{}\n", json_cmd.trim());
    if let Err(e) = sock.write_all(msg.as_bytes()) {
        println!("AI unavailable: write failed ({})", e);
        return None;
    }

    let mut response = String::new();
    use std::io::BufRead;
    let mut reader = std::io::BufReader::new(sock);
    match reader.read_line(&mut response) {
        Ok(_) => {}
        Err(e) => {
            println!("AI unavailable: read failed ({})", e);
            return None;
        }
    }

    match serde_json::from_str::<serde_json::Value>(&response) {
        Ok(resp) => Some(resp),
        Err(_) => Some(serde_json::json!({ "ok": true, "result": "(invalid response)" })),
    }
}

fn format_kernel_response(resp: &serde_json::Value) -> String {
    if resp["ok"].as_bool() == Some(true) {
        format_json_value(&resp["result"])
    } else {
        format!("Error: {}", resp["error"].as_str().unwrap_or("unknown"))
    }
}

fn check_kernel_status() {
    if socket_path().exists() {
        println!("[boot] Unix socket found at {}\n", socket_path().display());
    } else {
        println!("[boot] Unix socket NOT found — AI features disabled until kernel starts");
        println!("[boot] Run ./start.sh to start the Python kernel\n");
    }
}

fn get_status() -> String {
    let socket_exists = socket_path().exists();
    let ai_mode = AI_MODE.load(Ordering::SeqCst);
    let mut s = String::from("=== Bantu-OS Status ===\n");
    s.push_str(&format!(
        "Socket:  {} ({})\n",
        socket_path().display(),
        if socket_exists {
            "available"
        } else {
            "not found"
        }
    ));
    s.push_str(&format!(
        "AI mode: {}\n",
        if ai_mode { "enabled" } else { "disabled" }
    ));
    s.push_str(&format!("History: {} (file-backed)\n", HISTORY_FILE));
    if !socket_exists {
        s.push_str("\nHint: Run ./start.sh to start the kernel server");
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    /// Build a `next_line` source from a scripted list of answers; `None`
    /// yields end of input and `Some(Err(..))` yields a read error.
    fn scripted(
        answers: Vec<Result<Option<&'static str>, io::ErrorKind>>,
    ) -> impl FnMut() -> io::Result<Option<String>> {
        let queue = RefCell::new(std::collections::VecDeque::from(answers));
        move || match queue.borrow_mut().pop_front() {
            Some(Ok(Some(line))) => Ok(Some(line.to_string())),
            Some(Ok(None)) => Ok(None),
            Some(Err(kind)) => Err(io::Error::new(kind, "scripted error")),
            None => Ok(None),
        }
    }

    #[test]
    fn confirm_choice_parses_letters_and_words() {
        assert_eq!(ConfirmChoice::parse("y"), Some(ConfirmChoice::Approve));
        assert_eq!(ConfirmChoice::parse(" YES \n"), Some(ConfirmChoice::Approve));
        assert_eq!(ConfirmChoice::parse("s"), Some(ConfirmChoice::Skip));
        assert_eq!(ConfirmChoice::parse("Skip"), Some(ConfirmChoice::Skip));
        assert_eq!(ConfirmChoice::parse("a"), Some(ConfirmChoice::Abort));
        assert_eq!(ConfirmChoice::parse("abort"), Some(ConfirmChoice::Abort));
        assert_eq!(ConfirmChoice::parse("?"), Some(ConfirmChoice::Explain));
        assert_eq!(ConfirmChoice::parse("explain"), Some(ConfirmChoice::Explain));
        assert_eq!(ConfirmChoice::parse(""), None);
        assert_eq!(ConfirmChoice::parse("n"), None);
        assert_eq!(ConfirmChoice::parse("maybe"), None);
    }

    #[test]
    fn decision_wire_values_match_the_kernel_protocol() {
        assert_eq!(ConfirmChoice::Approve.decision(), "approve");
        assert_eq!(ConfirmChoice::Skip.decision(), "skip");
        assert_eq!(ConfirmChoice::Abort.decision(), "abort");
        assert_eq!(ConfirmChoice::Explain.decision(), "explain");
    }

    #[test]
    fn confirmation_reprompts_on_empty_and_unknown_input_then_accepts() {
        let mut out: Vec<u8> = Vec::new();
        let choice = read_confirmation_choice(
            scripted(vec![
                Ok(Some("\n")),
                Ok(Some("maybe\n")),
                Ok(Some("y\n")),
            ]),
            &mut out,
        )
        .unwrap();
        assert_eq!(choice, ConfirmChoice::Approve);
        let text = String::from_utf8(out).unwrap();
        assert_eq!(text.matches(CONFIRM_PROMPT).count(), 3, "{}", text);
        assert!(text.contains("No choice entered"), "{}", text);
        assert!(text.contains("'maybe' is not a choice"), "{}", text);
        assert!(text.contains("-> Approved."), "{}", text);
    }

    #[test]
    fn confirmation_each_valid_choice_says_what_was_chosen() {
        for (answer, expected, printed) in [
            ("s\n", ConfirmChoice::Skip, "-> Skipped."),
            ("a\n", ConfirmChoice::Abort, "-> Aborted."),
            ("?\n", ConfirmChoice::Explain, "-> Explanation requested."),
            ("YES\n", ConfirmChoice::Approve, "-> Approved."),
        ] {
            let mut out: Vec<u8> = Vec::new();
            let choice =
                read_confirmation_choice(scripted(vec![Ok(Some(answer))]), &mut out).unwrap();
            assert_eq!(choice, expected);
            let text = String::from_utf8(out).unwrap();
            assert_eq!(text.matches(CONFIRM_PROMPT).count(), 1, "{}", text);
            assert!(text.contains(printed), "answer {:?}: {}", answer, text);
        }
    }

    #[test]
    fn confirmation_treats_end_of_input_as_abort() {
        let mut out: Vec<u8> = Vec::new();
        let choice =
            read_confirmation_choice(scripted(vec![Ok(None)]), &mut out).unwrap();
        assert_eq!(choice, ConfirmChoice::Abort);
        let text = String::from_utf8(out).unwrap();
        assert!(text.contains("End of input — aborting."), "{}", text);
        assert!(!text.contains("-> Skipped."), "{}", text);
    }

    #[test]
    fn confirmation_treats_ctrl_c_as_abort() {
        let mut out: Vec<u8> = Vec::new();
        let choice = read_confirmation_choice(
            scripted(vec![Err(io::ErrorKind::Interrupted)]),
            &mut out,
        )
        .unwrap();
        assert_eq!(choice, ConfirmChoice::Abort);
        let text = String::from_utf8(out).unwrap();
        assert!(text.contains("Cancelled — aborting."), "{}", text);
    }

    #[test]
    fn confirmation_reprompts_after_invalid_input_before_ctrl_c() {
        let mut out: Vec<u8> = Vec::new();
        let choice = read_confirmation_choice(
            scripted(vec![
                Ok(Some("x\n")),
                Err(io::ErrorKind::Interrupted),
            ]),
            &mut out,
        )
        .unwrap();
        assert_eq!(choice, ConfirmChoice::Abort);
        let text = String::from_utf8(out).unwrap();
        assert_eq!(text.matches(CONFIRM_PROMPT).count(), 2, "{}", text);
    }

    #[test]
    fn confirmation_returns_other_read_errors_to_the_caller() {
        let mut out: Vec<u8> = Vec::new();
        let err = read_confirmation_choice(
            scripted(vec![Err(io::ErrorKind::BrokenPipe)]),
            &mut out,
        )
        .unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::BrokenPipe);
    }
}
