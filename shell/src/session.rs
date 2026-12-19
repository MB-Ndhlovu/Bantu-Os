//! Shell session state (login status) and prompt formatting.

/// Login state tracked by the shell so the prompt can show it.
#[derive(Debug, Default, Clone)]
pub struct Session {
    user: Option<String>,
}

impl Session {
    pub fn new() -> Self {
        Self { user: None }
    }

    /// Record a successful login.
    pub fn login(&mut self, username: impl Into<String>) {
        self.user = Some(username.into());
    }

    /// Forget the current user (logout).
    pub fn logout(&mut self) {
        self.user = None;
    }

    /// Currently logged-in user, if any.
    pub fn user(&self) -> Option<&str> {
        self.user.as_deref()
    }

    pub fn is_logged_in(&self) -> bool {
        self.user.is_some()
    }
}

/// Prompt for the current mode and login state.
///
/// Examples: `bantu[not logged in]> `, `bantu[alice]> `,
/// `bantu-ai[alice]> `.
pub fn prompt(ai_mode: bool, user: Option<&str>) -> String {
    let mode = if ai_mode { "bantu-ai" } else { "bantu" };
    match user {
        Some(name) => format!("{}[{}]> ", mode, name),
        None => format!("{}[not logged in]> ", mode),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prompt_shows_logged_out_state() {
        assert_eq!(prompt(false, None), "bantu[not logged in]> ");
        assert_eq!(prompt(true, None), "bantu-ai[not logged in]> ");
    }

    #[test]
    fn prompt_shows_logged_in_user() {
        assert_eq!(prompt(false, Some("alice")), "bantu[alice]> ");
        assert_eq!(prompt(true, Some("alice")), "bantu-ai[alice]> ");
    }

    #[test]
    fn session_tracks_login_and_logout() {
        let mut session = Session::new();
        assert!(!session.is_logged_in());
        assert_eq!(prompt(false, session.user()), "bantu[not logged in]> ");

        session.login("alice");
        assert!(session.is_logged_in());
        assert_eq!(session.user(), Some("alice"));
        assert_eq!(prompt(false, session.user()), "bantu[alice]> ");

        session.logout();
        assert!(!session.is_logged_in());
        assert_eq!(session.user(), None);
        assert_eq!(prompt(false, session.user()), "bantu[not logged in]> ");
    }
}
