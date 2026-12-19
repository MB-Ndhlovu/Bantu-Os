//! Integration tests for bantu-shell

use bantu_shell::parser;
use bantu_shell::tools::ToolRegistry;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::io::{AsRawFd, FromRawFd};
use std::os::unix::net::UnixListener;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

/// Minimal pseudo-terminal harness so the interactive (rustyline) path can be
/// driven from a test: keystrokes go in, SIGINT is delivered to the shell's
/// process group exactly as a terminal would.
struct PtyShell {
    child: Child,
    master: std::fs::File,
    output: String,
}

impl PtyShell {
    fn spawn(cwd: &Path, envs: &[(&str, &str)]) -> Self {
        let mut master_fd: libc::c_int = 0;
        let mut slave_fd: libc::c_int = 0;
        let rc = unsafe {
            libc::openpty(
                &mut master_fd,
                &mut slave_fd,
                std::ptr::null_mut(),
                std::ptr::null(),
                std::ptr::null(),
            )
        };
        assert_eq!(rc, 0, "openpty failed");
        let master = unsafe { std::fs::File::from_raw_fd(master_fd) };
        let slave = unsafe { std::fs::File::from_raw_fd(slave_fd) };
        let flags = unsafe { libc::fcntl(master.as_raw_fd(), libc::F_GETFL) };
        assert!(
            unsafe { libc::fcntl(master.as_raw_fd(), libc::F_SETFL, flags | libc::O_NONBLOCK) } == 0,
            "could not set the pty master non-blocking"
        );

        let mut cmd = Command::new(env!("CARGO_BIN_EXE_bantu"));
        cmd.current_dir(cwd)
            .env("TERM", "xterm")
            .env_remove("BANTU_SOCK_PATH")
            .stdin(Stdio::from(slave.try_clone().expect("clone pty slave")))
            .stdout(Stdio::from(slave.try_clone().expect("clone pty slave")))
            .stderr(Stdio::from(slave));
        for (key, value) in envs {
            cmd.env(key, value);
        }
        // Own process group so SIGINT mirrors a terminal Ctrl+C (parent and
        // any child commands get it).
        cmd.process_group(0);
        let child = cmd.spawn().expect("spawn bantu shell on a pty");
        Self {
            child,
            master,
            output: String::new(),
        }
    }

    fn output(&self) -> &str {
        &self.output
    }

    fn pump(&mut self, duration: Duration) {
        let deadline = Instant::now() + duration;
        let mut buf = [0u8; 4096];
        loop {
            match self.master.read(&mut buf) {
                Ok(0) => return,
                Ok(n) => self.output.push_str(&String::from_utf8_lossy(&buf[..n])),
                Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                    if Instant::now() >= deadline {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(10));
                }
                Err(_) => return,
            }
        }
    }

    fn send(&mut self, text: &str) {
        let mut bytes = text.as_bytes();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !bytes.is_empty() {
            match self.master.write(bytes) {
                Ok(n) => bytes = &bytes[n..],
                Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                    assert!(Instant::now() < deadline, "pty write blocked");
                    self.pump(Duration::from_millis(20));
                }
                Err(err) => panic!("pty write failed: {}", err),
            }
        }
    }

    /// Deliver SIGINT to the shell's process group (what Ctrl+C does).
    fn interrupt(&self) {
        let pid = self.child.id() as libc::pid_t;
        unsafe {
            libc::kill(-pid, libc::SIGINT);
        }
    }

    fn wait_for(&mut self, needle: &str) -> bool {
        self.wait_for_from(0, needle)
    }

    fn wait_for_from(&mut self, offset: usize, needle: &str) -> bool {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            if self.output[offset..].contains(needle) {
                return true;
            }
            if Instant::now() >= deadline {
                return false;
            }
            self.pump(Duration::from_millis(50));
        }
    }

    fn is_alive(&mut self) -> bool {
        self.child.try_wait().expect("try_wait").is_none()
    }

    fn wait_status(&mut self) -> ExitStatus {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            self.pump(Duration::from_millis(50));
            if let Some(status) = self.child.try_wait().expect("try_wait") {
                return status;
            }
            assert!(
                Instant::now() < deadline,
                "shell did not exit; output so far:\n{}",
                self.output
            );
        }
    }
}

impl Drop for PtyShell {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

const PROMPT_LOGGED_OUT: &str = "bantu[not logged in]> ";

/// Feed `input` to the shell binary on stdin (non-interactive path) and return
/// everything it printed on stdout.
fn run_shell(input: &str) -> String {
    let mut child = Command::new(env!("CARGO_BIN_EXE_bantu"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn bantu shell binary");
    child
        .stdin
        .as_mut()
        .expect("stdin piped")
        .write_all(input.as_bytes())
        .expect("write shell input");
    let out = child.wait_with_output().expect("wait for shell");
    assert!(
        out.status.success(),
        "shell exited with {:?}: {}",
        out.status.code(),
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).to_string()
}

#[test]
fn test_integration_list_command() {
    let registry = ToolRegistry::new();
    let result = parser::parse("list files");
    assert!(result.is_ok());
    let call = result.unwrap();
    let output = registry.execute(&call.tool, &call.args);
    assert!(output.is_ok());
}

#[test]
fn test_integration_cat_command() {
    let result = parser::parse("cat /etc/hostname");
    assert!(result.is_ok());
    let call = result.unwrap();
    assert_eq!(call.tool, "cat");
}

#[test]
fn test_integration_ps_command() {
    let result = parser::parse("show processes");
    assert!(result.is_ok());
    let call = result.unwrap();
    assert_eq!(call.tool, "ps");
}

#[test]
fn test_natural_language_parsing() {
    let test_cases = vec![
        ("list files", "ls"),
        ("show running processes", "ps"),
        ("cat /etc/passwd", "cat"),
        ("where am i", "pwd"),
        ("who is the user", "whoami"),
        ("show", "ls"),
        ("show ./some/path", "cat"),
        ("where is file.txt", "grep"),
    ];

    for (input, expected_tool) in test_cases {
        let result = parser::parse(input);
        assert!(result.is_ok(), "Failed to parse: {}", input);
        let call = result.unwrap();
        assert_eq!(call.tool, expected_tool, "Failed for input: {}", input);
    }
}

#[test]
fn test_parser_known_tools_exist_in_registry() {
    let registry = ToolRegistry::new();
    for tool in parser::KNOWN_TOOLS {
        assert!(
            registry.get_tool(tool).is_some(),
            "parser tool '{}' is missing from the registry",
            tool
        );
    }
}

#[test]
fn test_unknown_command_runs_through_shell_fallback() {
    // `printf` is not a parser tool, so this only works via `sh -c`.
    let output = run_shell("printf fallback-ok\n");
    assert!(
        output.contains("fallback-ok"),
        "unknown command did not reach the shell fallback:\n{}",
        output
    );
}

#[test]
fn test_unknown_command_with_args_reaches_fallback() {
    // Mirrors `git status` / `vim x`: unknown binary plus arguments.
    let output = run_shell("git --version\n");
    assert!(
        output.contains("git version"),
        "unknown command with args did not reach the shell fallback:\n{}",
        output
    );
}

#[test]
fn test_shell_pipeline_reaches_fallback() {
    let output = run_shell("printf 'alpha\\nbeta\\ngamma\\n' | head -n 1\n");
    assert!(
        output.contains("alpha") && !output.contains("beta"),
        "pipeline was not run by the shell fallback:\n{}",
        output
    );
}

#[test]
fn test_tool_error_is_printed_readably() {
    // `cat` with no path is a built-in argument error, not a fallback case.
    let output = run_shell("cat\n");
    assert!(
        output.contains("Error: Expected file path"),
        "expected a readable tool error:\n{}",
        output
    );
    assert!(
        !output.contains("InvalidArgs") && !output.contains("ExecutionFailed"),
        "raw Rust Debug error leaked to the user:\n{}",
        output
    );
}

#[test]
fn test_ctrl_c_clears_the_line_and_keeps_the_shell_alive() {
    let dir = tempfile::tempdir().unwrap();
    let mut shell = PtyShell::spawn(dir.path(), &[]);
    assert!(
        shell.wait_for(PROMPT_LOGGED_OUT),
        "shell never showed its prompt:\n{}",
        shell.output()
    );

    shell.send("partial-command");
    shell.pump(Duration::from_millis(200));
    shell.interrupt();

    assert!(
        shell.wait_for("line cleared"),
        "Ctrl+C did not report a cleared line:\n{}",
        shell.output()
    );
    assert!(shell.is_alive(), "Ctrl+C killed the shell");
    assert!(
        shell.wait_for(PROMPT_LOGGED_OUT),
        "prompt did not come back after Ctrl+C:\n{}",
        shell.output()
    );

    // The shell still works after the interrupt.
    let mark = shell.output().len();
    shell.send("help\n");
    assert!(
        shell.wait_for_from(mark, "Available commands"),
        "shell no longer runs commands after Ctrl+C:\n{}",
        shell.output()
    );
    assert!(
        shell.wait_for_from(mark, PROMPT_LOGGED_OUT),
        "prompt did not come back after running a command:\n{}",
        shell.output()
    );

    shell.send("exit\n");
    assert!(shell.wait_status().success(), "shell exited abnormally");
}

#[test]
fn test_ctrl_c_during_a_running_command_keeps_the_shell_alive() {
    let dir = tempfile::tempdir().unwrap();
    let mut shell = PtyShell::spawn(dir.path(), &[]);
    assert!(shell.wait_for(PROMPT_LOGGED_OUT));

    let mark = shell.output().len();
    shell.send("sleep 20\n");
    shell.pump(Duration::from_millis(300));
    shell.interrupt();

    // The child command is interrupted and the prompt comes back.
    assert!(
        shell.wait_for_from(mark, "Command exited"),
        "Ctrl+C did not interrupt the running command:\n{}",
        shell.output()
    );
    assert!(shell.is_alive(), "Ctrl+C killed the shell");
    assert!(
        shell.wait_for_from(mark, PROMPT_LOGGED_OUT),
        "prompt did not come back after Ctrl+C:\n{}",
        shell.output()
    );

    shell.send("exit\n");
    assert!(shell.wait_status().success(), "shell exited abnormally");
}

#[test]
fn test_tab_completes_file_paths_relative_to_current_directory() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(dir.path().join("alpha.txt"), "hi").unwrap();
    std::fs::write(dir.path().join("beta.txt"), "hi").unwrap();
    std::fs::create_dir(dir.path().join("subdir")).unwrap();

    let mut shell = PtyShell::spawn(dir.path(), &[]);
    assert!(shell.wait_for(PROMPT_LOGGED_OUT));

    shell.send("cat al\t");
    assert!(
        shell.wait_for("alpha.txt"),
        "Tab did not complete a file in the current directory:\n{}",
        shell.output()
    );

    shell.send("\u{15}"); // ctrl+u — clear the line
    let mark = shell.output().len();
    shell.send("ls subd\t");
    assert!(
        shell.wait_for_from(mark, "subdir/"),
        "Tab did not complete a directory in the current directory:\n{}",
        shell.output()
    );

    shell.send("\u{15}");
    shell.send("exit\n");
    assert!(shell.wait_status().success(), "shell exited abnormally");
}

#[test]
fn test_tab_completes_ai_subcommands() {
    let dir = tempfile::tempdir().unwrap();
    let mut shell = PtyShell::spawn(dir.path(), &[]);
    assert!(shell.wait_for(PROMPT_LOGGED_OUT));

    shell.send("ai o\t");
    assert!(
        shell.wait_for("ai on"),
        "Tab did not complete the `ai` subcommand:\n{}",
        shell.output()
    );

    shell.send("\u{15}");
    shell.send("exit\n");
    assert!(shell.wait_status().success(), "shell exited abnormally");
}

/// Spin up a tiny fake kernel socket so login/logout can be exercised without
/// the Python engine.
fn spawn_fake_kernel(socket_path: &Path) {
    let listener = UnixListener::bind(socket_path).expect("bind fake kernel socket");
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { break };
            let mut reader = BufReader::new(stream.try_clone().expect("clone kernel stream"));
            let mut line = String::new();
            if reader.read_line(&mut line).is_err() {
                break;
            }
            let request: serde_json::Value =
                serde_json::from_str(line.trim()).unwrap_or(serde_json::Value::Null);
            let response = match request["cmd"].as_str() {
                Some("login") => serde_json::json!({
                    "ok": true,
                    "result": format!(
                        "Logged in as {}",
                        request["username"].as_str().unwrap_or("")
                    ),
                    "username": request["username"].clone(),
                }),
                Some("logout") => serde_json::json!({ "ok": true, "result": "Logged out." }),
                _ => serde_json::json!({ "ok": true, "result": "ok" }),
            };
            let payload = format!("{}\n", response);
            let _ = stream.write_all(payload.as_bytes());
        }
    });
}

#[test]
fn test_prompt_shows_login_state() {
    let dir = tempfile::tempdir().unwrap();
    let socket_path = dir.path().join("bantu.sock");
    spawn_fake_kernel(&socket_path);
    let socket_env = socket_path.to_string_lossy().to_string();

    let mut shell = PtyShell::spawn(dir.path(), &[("BANTU_SOCK_PATH", &socket_env)]);
    assert!(
        shell.wait_for(PROMPT_LOGGED_OUT),
        "prompt did not show the logged-out state:\n{}",
        shell.output()
    );

    shell.send("login alice\n");
    assert!(
        shell.wait_for("bantu[alice]> "),
        "prompt did not show the logged-in user:\n{}",
        shell.output()
    );

    let mark = shell.output().len();
    shell.send("logout\n");
    assert!(
        shell.wait_for_from(mark, PROMPT_LOGGED_OUT),
        "prompt did not return to the logged-out state:\n{}",
        shell.output()
    );

    shell.send("exit\n");
    assert!(shell.wait_status().success(), "shell exited abnormally");
}
