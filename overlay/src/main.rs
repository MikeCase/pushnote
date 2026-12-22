//! pushnote-overlay — the preview card pushnote's daemon spawns for each voice note.
//!
//! One JSON object on stdin describes the preview; one JSON line on stdout reports what the
//! user chose. Nothing else is ever written to stdout.
//!
//! ```text
//! stdin:  {"text": "...", "chips": ["repo `pushnote`", ...], "destination": "Notecraft", "timeout_s": 30}
//! stdout: {"action":"save","text":"..."} | {"action":"discard"} | {"action":"rerecord"}
//! ```
//!
//! Enter saves (empty text is a discard), Esc discards, Ctrl+R re-records. After `timeout_s`
//! seconds without a key or edit the card saves the text as-is (or discards if it is empty), so
//! a forgotten preview never leaves the process hanging.

mod theme;
mod view;

use std::io::{IsTerminal, Read, Write};
use std::sync::OnceLock;
use std::time::Duration;

use rune::{
    App, AppHandle, AppSpec, DisplayTarget, Key, KeyEvent, KeyPolicy, OverlayHandle, OverlayInput,
    OverlayLevel, OverlayOptions, OverlaySpec, RunOptions, ScreenEdge, TextEdit, Tx, WindowSpec,
};
use serde_json::{json, Value};

const OVERLAY_NAME: &str = "pushnote-overlay";
const DEFAULT_TIMEOUT_S: f64 = 30.0;
/// Window inset from the top of the primary display's work area. The card's own top lands
/// `TOP_MARGIN + SHADOW_PAD.1` (48 pt) below it.
const TOP_MARGIN: f32 = 30.0;

/// Rendered when the binary is run by hand (stdin is a terminal) or by the headless tooling CLI
/// with no piped preview, so `--snap` and friends have something to show.
const DEMO: &str = r#"{
  "text": "Check the reconnect backoff in the proxy client, it's probably too short for the VPN case.",
  "chips": ["repo `pushnote`", "branch `main`", "app `Code`"],
  "destination": "Notecraft",
  "timeout_s": 30
}"#;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Save,
    Discard,
    Rerecord,
}

#[derive(Debug, Clone)]
struct Preview {
    text: String,
    chips: Vec<String>,
    destination: String,
    /// `None` disables the idle auto-save.
    timeout_s: Option<f64>,
}

impl Default for Preview {
    fn default() -> Self {
        Self {
            text: String::new(),
            chips: Vec::new(),
            destination: String::new(),
            timeout_s: Some(DEFAULT_TIMEOUT_S),
        }
    }
}

pub struct State {
    pub note: TextEdit,
    pub chips: Vec<String>,
    pub destination: String,
    pub handle: Option<OverlayHandle<State>>,
    /// The windowless host app's handle; `finish` uses it to end the process from the overlay.
    pub app: Option<AppHandle<State>>,
    timeout_s: Option<f64>,
    /// Latest frame clock, updated by `poll`.
    now: f64,
    /// Frame clock at the last key, edit, or press; negative until the first frame.
    idle_since: f64,
    /// The deadline the runtime's wake timer is currently set for.
    armed: Option<f64>,
    /// Set once the answer is out, so a late timer or key can't emit a second line.
    done: bool,
}

/// The parsed stdin payload, read before the event loop starts; `init` picks it up.
static PREVIEW: OnceLock<Preview> = OnceLock::new();

fn init() -> State {
    let preview = PREVIEW.get().cloned().unwrap_or_default();
    let mut note = TextEdit::new(preview.text.clone());
    // Preselect the transcript so typing replaces it and Ctrl+A / Backspace behave as expected.
    note.set_selection(0, note.text.len());
    note.focused = true;
    State {
        note,
        chips: preview.chips,
        destination: preview.destination,
        handle: None,
        app: None,
        timeout_s: preview.timeout_s,
        now: 0.0,
        idle_since: -1.0,
        armed: None,
        done: false,
    }
}

impl State {
    /// Record input activity: restarts the idle countdown.
    pub fn touch(&mut self) {
        self.idle_since = self.now.max(0.0);
    }

    fn deadline(&self) -> Option<f64> {
        let timeout = self.timeout_s?;
        (self.idle_since >= 0.0).then_some(self.idle_since + timeout)
    }
}

/// Emit the answer, hide the card, and leave.
pub fn finish(s: &mut State, tx: &mut Tx, action: Action) {
    if s.done {
        return;
    }
    s.done = true;
    let text = s.note.text.clone();
    // Saving an empty (or blank) note is the same as discarding it.
    let action = if action == Action::Save && text.trim().is_empty() {
        Action::Discard
    } else {
        action
    };
    emit(action, &text);
    if let Some(handle) = &s.handle {
        handle.hide();
    }
    // `tx.quit()` alone ends a headless run but does not stop the live host app on X11, so the
    // host's own handle is asked as well.
    if let Some(app) = &s.app {
        app.quit();
    }
    tx.quit();
}

/// The one stdout line for an answer.
fn answer_line(action: Action, text: &str) -> String {
    match action {
        Action::Save => json!({ "action": "save", "text": text }).to_string(),
        Action::Discard => json!({ "action": "discard" }).to_string(),
        Action::Rerecord => json!({ "action": "rerecord" }).to_string(),
    }
}

fn emit(action: Action, text: &str) {
    let line = answer_line(action, text);
    let mut out = std::io::stdout().lock();
    let _ = out.write_all(line.as_bytes());
    let _ = out.write_all(b"\n");
    let _ = out.flush();
}

/// Keys seen before the focused control (`Escape` would otherwise blur the field first, and
/// `Ctrl+R` is never the field's to handle), so one press acts at once.
fn card_key(s: &mut State, ev: &KeyEvent, tx: &mut Tx) -> bool {
    s.touch();
    match ev.key {
        Key::Escape => {
            finish(s, tx, Action::Discard);
            true
        }
        Key::Command('r') if ev.mods.cmd => {
            finish(s, tx, Action::Rerecord);
            true
        }
        _ => false,
    }
}

/// Keys no control took: Enter saves even if the field somehow isn't focused, and the overlay's
/// own shortcuts still work there.
fn overlay_key(s: &mut State, ev: &KeyEvent, tx: &mut Tx) -> bool {
    s.touch();
    match ev.key {
        Key::Escape => {
            finish(s, tx, Action::Discard);
            true
        }
        Key::Enter => {
            finish(s, tx, Action::Save);
            true
        }
        Key::Command('r') if ev.mods.cmd => {
            finish(s, tx, Action::Rerecord);
            true
        }
        _ => false,
    }
}

/// Frame clock and the idle auto-save timer.
fn poll(s: &mut State, t: f64, tx: &mut Tx) -> bool {
    s.now = t;
    if s.done {
        return false;
    }
    if s.idle_since < 0.0 {
        s.idle_since = t;
    }
    let Some(deadline) = s.deadline() else {
        return false;
    };
    if t >= deadline {
        finish(s, tx, Action::Save);
        return false;
    }
    if s.armed != Some(deadline) {
        tx.wake_after(Duration::from_secs_f64((deadline - t).max(0.005)));
        s.armed = Some(deadline);
    }
    false
}

fn main() {
    // The tooling CLI (`--snap`, `--tree`, `--script`, ...) runs the same app headlessly; it
    // takes arguments, which a daemon never passes.
    let tooling = std::env::args_os().len() > 1;
    let preview = match read_preview(tooling) {
        Ok(preview) => preview,
        Err(err) => {
            eprintln!("pushnote-overlay: {err}");
            std::process::exit(2);
        }
    };
    let _ = PREVIEW.set(preview);

    rune::run_windows_with(RunOptions { accessory: false }, |_displays| {
        let size = view::window_size();
        let spec = AppSpec {
            families: (theme::SANS, theme::MONO),
            ..AppSpec::new(OVERLAY_NAME, (1.0, 1.0), init, view::view)
        };
        let mut app = App::new(spec).windowless();
        let app_handle = app.handle();
        let overlay = app.overlay(
            OverlaySpec::new(OVERLAY_NAME, size, view::view)
                .edge(ScreenEdge::Top)
                .margin(TOP_MARGIN)
                .animate_reveal()
                .poll(poll)
                .options(OverlayOptions {
                    display: DisplayTarget::Primary,
                    level: OverlayLevel::AboveOverlays,
                    input: OverlayInput::Regions,
                    keys: KeyPolicy::OnDemand,
                    prewarm: true,
                    ..Default::default()
                })
                .on_key(overlay_key),
            init(),
        );
        let stored = overlay.clone();
        overlay.update(move |s, _| {
            s.handle = Some(stored.clone());
            s.app = Some(app_handle.clone());
        });
        overlay.show();
        overlay.request_keys();
        vec![WindowSpec::from_app("host", app)]
    });
}

/// Read the one JSON preview object from stdin. A terminal (run by hand) or a CLI run with
/// nothing piped gets the demo note instead; a piped payload that is empty or malformed is an
/// error.
fn read_preview(tooling: bool) -> Result<Preview, String> {
    let mut stdin = std::io::stdin();
    if stdin.is_terminal() {
        return parse_preview(DEMO);
    }
    let mut raw = String::new();
    stdin
        .read_to_string(&mut raw)
        .map_err(|err| format!("could not read stdin: {err}"))?;
    if raw.trim().is_empty() {
        if tooling {
            return parse_preview(DEMO);
        }
        return Err("expected one JSON preview object on stdin, got nothing".into());
    }
    parse_preview(&raw)
}

fn parse_preview(raw: &str) -> Result<Preview, String> {
    let value: Value =
        serde_json::from_str(raw).map_err(|err| format!("invalid JSON on stdin: {err}"))?;
    let object = value
        .as_object()
        .ok_or_else(|| "expected a JSON object on stdin".to_owned())?;

    let text = match object.get("text") {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(text)) => text.clone(),
        Some(other) => return Err(format!("`text` must be a string, got {other}")),
    };

    let mut chips = Vec::new();
    match object.get("chips") {
        None | Some(Value::Null) => {}
        Some(Value::Array(items)) => {
            for item in items {
                match item {
                    Value::String(chip) => chips.push(chip.clone()),
                    other => {
                        return Err(format!("`chips` must be an array of strings, got {other}"))
                    }
                }
            }
        }
        Some(other) => return Err(format!("`chips` must be an array of strings, got {other}")),
    }

    let destination = match object.get("destination") {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(name)) => name.clone(),
        Some(other) => return Err(format!("`destination` must be a string, got {other}")),
    };

    let timeout_s = match object.get("timeout_s") {
        None | Some(Value::Null) => Some(DEFAULT_TIMEOUT_S),
        Some(Value::Number(number)) => number
            .as_f64()
            .filter(|seconds| seconds.is_finite() && *seconds > 0.0),
        Some(other) => return Err(format!("`timeout_s` must be a number, got {other}")),
    };

    Ok(Preview {
        text,
        chips,
        destination,
        timeout_s,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_the_documented_payload() {
        let p = parse_preview(
            r#"{"text":"hello \u2014 world","chips":["repo `pushnote`"],"destination":"Notecraft","timeout_s":30,"extra":1}"#,
        )
        .unwrap();
        assert_eq!(p.text, "hello — world");
        assert_eq!(p.chips, vec!["repo `pushnote`".to_owned()]);
        assert_eq!(p.destination, "Notecraft");
        assert_eq!(p.timeout_s, Some(30.0));
    }

    #[test]
    fn tolerates_missing_fields() {
        let p = parse_preview("{}").unwrap();
        assert!(p.text.is_empty() && p.chips.is_empty() && p.destination.is_empty());
        assert_eq!(p.timeout_s, Some(DEFAULT_TIMEOUT_S));
        let p = parse_preview(r#"{"timeout_s":0}"#).unwrap();
        assert_eq!(p.timeout_s, None);
    }

    #[test]
    fn rejects_wrong_shapes() {
        assert!(parse_preview("[]").is_err());
        assert!(parse_preview("{").is_err());
        assert!(parse_preview(r#"{"text":3}"#).is_err());
        assert!(parse_preview(r#"{"chips":"a"}"#).is_err());
        assert!(parse_preview(r#"{"chips":[1]}"#).is_err());
        assert!(parse_preview(r#"{"destination":true}"#).is_err());
        assert!(parse_preview(r#"{"timeout_s":"30"}"#).is_err());
    }

    #[test]
    fn chip_split_covers_both_daemon_styles() {
        assert_eq!(
            view::split_chip("repo `pushnote`"),
            (Some("repo"), "pushnote")
        );
        assert_eq!(
            view::split_chip("branch fix/backoff"),
            (Some("branch"), "fix/backoff")
        );
        assert_eq!(view::split_chip("standalone"), (None, "standalone"));
    }

    #[test]
    fn answers_are_single_json_lines() {
        assert_eq!(
            answer_line(Action::Save, "a \"quoted\"\nline"),
            r#"{"action":"save","text":"a \"quoted\"\nline"}"#
        );
        assert_eq!(
            answer_line(Action::Discard, "ignored"),
            r#"{"action":"discard"}"#
        );
        assert_eq!(
            answer_line(Action::Rerecord, "ignored"),
            r#"{"action":"rerecord"}"#
        );
        assert_eq!(answer_line(Action::Save, "line\nbreak").lines().count(), 1);
    }
}
