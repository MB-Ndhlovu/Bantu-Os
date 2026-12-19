//! Tab completion for the Bantu-OS shell.
//!
//! Completes command names in the first word, `ai` subcommands (`on` / `off`)
//! as the first argument of `ai`, and file paths relative to the shell's
//! current directory everywhere else.

use rustyline::completion::{Completer, Pair};
use rustyline::highlight::Highlighter;
use rustyline::hint::Hinter;
use rustyline::validate::Validator;
use rustyline::{Context, Helper};
use std::path::{Path, PathBuf};

/// Subcommands accepted by the `ai` command.
pub const AI_SUBCOMMANDS: [&str; 2] = ["on", "off"];

/// rustyline helper that completes commands, `ai` subcommands and file paths.
pub struct CommandCompleter {
    commands: Vec<String>,
}

impl CommandCompleter {
    pub fn new(commands: Vec<String>) -> Self {
        Self { commands }
    }
}

impl Completer for CommandCompleter {
    type Candidate = Pair;

    fn complete(
        &self,
        line: &str,
        pos: usize,
        _ctx: &Context<'_>,
    ) -> rustyline::Result<(usize, Vec<Pair>)> {
        let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
        Ok(complete(line, pos, &self.commands, &cwd))
    }
}

impl Hinter for CommandCompleter {
    type Hint = String;
}
impl Highlighter for CommandCompleter {}
impl Validator for CommandCompleter {}
impl Helper for CommandCompleter {}

/// Compute completions for the word ending at `pos` in `line`.
///
/// Returns the byte offset where the completed word starts and the candidate
/// pairs to show. `cwd` is the directory relative paths are resolved against.
pub fn complete(line: &str, pos: usize, commands: &[String], cwd: &Path) -> (usize, Vec<Pair>) {
    let mut pos = pos.min(line.len());
    while pos > 0 && !line.is_char_boundary(pos) {
        pos -= 1;
    }

    let start = line[..pos]
        .rfind(char::is_whitespace)
        .map_or(0, |index| index + 1);
    let prefix = &line[start..pos];

    // First word: complete shell command names.
    if line[..start].trim().is_empty() {
        return (start, word_candidates(prefix, commands.iter().cloned()));
    }

    // `ai <subcommand>`: prefer `on` / `off` over file paths.
    let words: Vec<&str> = line[..start].split_whitespace().collect();
    if words.as_slice() == ["ai"] {
        let subcommands = word_candidates(prefix, AI_SUBCOMMANDS.iter().map(|s| s.to_string()));
        if prefix.is_empty() || !subcommands.is_empty() {
            return (start, subcommands);
        }
    }

    // Anywhere else the token is an argument: complete file paths.
    (start, path_candidates(prefix, cwd))
}

fn word_candidates<I>(prefix: &str, words: I) -> Vec<Pair>
where
    I: Iterator<Item = String>,
{
    words
        .filter(|word| word.starts_with(prefix))
        .map(|word| Pair {
            display: word.clone(),
            replacement: word,
        })
        .collect()
}

fn path_candidates(prefix: &str, cwd: &Path) -> Vec<Pair> {
    let (dir_prefix, name_prefix) = split_path_prefix(prefix);
    let base = resolve_dir(dir_prefix, cwd);
    let entries = match std::fs::read_dir(&base) {
        Ok(entries) => entries,
        Err(_) => return Vec::new(),
    };
    let show_hidden = name_prefix.starts_with('.');

    let mut matches: Vec<(String, bool)> = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') && !show_hidden {
            continue;
        }
        if !name.starts_with(name_prefix) {
            continue;
        }
        let is_dir = entry.file_type().map(|kind| kind.is_dir()).unwrap_or(false);
        matches.push((name, is_dir));
    }
    matches.sort();

    matches
        .into_iter()
        .map(|(name, is_dir)| {
            // Directories keep the path open for another Tab; files end the word.
            let replacement = if is_dir {
                format!("{}{}/", dir_prefix, name)
            } else {
                format!("{}{} ", dir_prefix, name)
            };
            Pair {
                display: format!("{}{}", dir_prefix, name),
                replacement,
            }
        })
        .collect()
}

/// Split a token into the directory part (including the trailing `/`) and the
/// partial file name being completed.
fn split_path_prefix(prefix: &str) -> (&str, &str) {
    match prefix.rfind('/') {
        Some(index) => prefix.split_at(index + 1),
        None => ("", prefix),
    }
}

/// Turn the directory part of a token into a path on disk.
fn resolve_dir(dir_prefix: &str, cwd: &Path) -> PathBuf {
    if dir_prefix.is_empty() {
        return cwd.to_path_buf();
    }
    if let Some(rest) = dir_prefix.strip_prefix("~/") {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    let path = Path::new(dir_prefix);
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        cwd.join(path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn commands() -> Vec<String> {
        ["ai", "cat", "clear", "exit", "help", "ls"]
            .into_iter()
            .map(String::from)
            .collect()
    }

    fn replacements(pairs: &[Pair]) -> Vec<String> {
        pairs.iter().map(|pair| pair.replacement.clone()).collect()
    }

    #[test]
    fn completes_command_names_on_first_word() {
        let (start, pairs) = complete("he", 2, &commands(), Path::new("/"));
        assert_eq!(start, 0);
        assert_eq!(replacements(&pairs), vec!["help".to_string()]);
    }

    #[test]
    fn completes_ai_subcommands() {
        let (start, pairs) = complete("ai o", 4, &commands(), Path::new("/"));
        assert_eq!(start, 3);
        assert_eq!(
            replacements(&pairs),
            vec!["on".to_string(), "off".to_string()]
        );
    }

    #[test]
    fn completes_ai_subcommands_for_empty_prefix() {
        let (start, pairs) = complete("ai ", 3, &commands(), Path::new("/"));
        assert_eq!(start, 3);
        assert_eq!(
            replacements(&pairs),
            vec!["on".to_string(), "off".to_string()]
        );
    }

    #[test]
    fn completes_paths_relative_to_current_directory() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir(dir.path().join("src")).unwrap();
        std::fs::write(dir.path().join("README.md"), "hi").unwrap();
        std::fs::write(dir.path().join("readme.txt"), "hi").unwrap();
        std::fs::write(dir.path().join(".hidden"), "hi").unwrap();
        std::fs::write(dir.path().join("src").join("main.rs"), "fn main() {}").unwrap();

        // Bare argument: completes names in the current directory.
        let (start, pairs) = complete("cat re", 6, &commands(), dir.path());
        assert_eq!(start, 4);
        assert_eq!(replacements(&pairs), vec!["readme.txt ".to_string()]);

        // Matching is case sensitive, like the rest of the shell.
        let (_, pairs) = complete("cat RE", 6, &commands(), dir.path());
        assert_eq!(replacements(&pairs), vec!["README.md ".to_string()]);

        // Directories keep the trailing slash.
        let (start, pairs) = complete("ls sr", 5, &commands(), dir.path());
        assert_eq!(start, 3);
        assert_eq!(replacements(&pairs), vec!["src/".to_string()]);

        // Nested path: relative to the current directory, not to `/`.
        let (start, pairs) = complete("cat src/ma", 10, &commands(), dir.path());
        assert_eq!(start, 4);
        assert_eq!(replacements(&pairs), vec!["src/main.rs ".to_string()]);

        // Hidden files only show up when explicitly requested.
        let (_, pairs) = complete("cat .", 5, &commands(), dir.path());
        assert_eq!(replacements(&pairs), vec![".hidden ".to_string()]);
    }

    #[test]
    fn unknown_ai_argument_falls_back_to_paths() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("notes.md"), "hi").unwrap();
        let (start, pairs) = complete("ai no", 5, &commands(), dir.path());
        assert_eq!(start, 3);
        assert_eq!(replacements(&pairs), vec!["notes.md ".to_string()]);
    }
}
