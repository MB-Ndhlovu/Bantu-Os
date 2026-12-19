//! Integration tests for bantu-shell

use bantu_shell::parser;
use bantu_shell::tools::ToolRegistry;
use std::io::Write;
use std::process::{Command, Stdio};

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
