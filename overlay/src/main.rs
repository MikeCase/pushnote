//! pushnote-overlay — the preview card pushnote's daemon spawns for each voice note.
//!
//! One JSON object on stdin describes the preview; one JSON line on stdout reports what the
//! user chose. Nothing else is ever written to stdout.
//!
//! ```text
//! stdin:  {"text": "...", "chips": ["repo `pushnote`", ...],
//!          "destinations": [{"id": "notecraft", "label": "Notecraft"}, ...],
//!          "destination": "notecraft", "timeout_s": 30}
//! stdout: {"action":"save","destination":"notecraft","text":"..."}
//!       | {"action":"discard","destination":"notecraft"}
//!       | {"action":"rerecord","destination":"notecraft"}
//! ```
//!
//! Enter saves (empty text is a discard), Esc discards, Ctrl+R re-records, Ctrl+D cycles the
//! destination (clicking the destination pill does the same). After `timeout_s` seconds without
//! a key, edit or press the card saves the text as-is (or discards if it is empty), so a
//! forgotten preview never leaves the process hanging.

// Release Windows builds are GUI-subsystem executables: no console window opens for the daemon's
// preview card (closing such a window would abort the process). Debug builds keep the console
// for Rune's headless tooling (`--snap`), tests and stdout diagnostics.
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

mod theme;
mod view;

use std::io::{IsTerminal, Read, Write};
use std::sync::OnceLock;
use std::time::Duration;

use rune::{
    App, AppHandle, AppSpec, DisplayTarget, Key, KeyEvent, KeyPolicy, OverlayHandle, OverlayInput,
    OverlayLevel, OverlayOptions, OverlaySpec, RunOptions, ScreenEdge, TextEdit, Tx, WindowSpec,
};
use serde_json::{json, Map, Value};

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
  "destinations": [
    {"id": "notecraft", "label": "Notecraft"},
    {"id": "anchor", "label": "Anchor"},
    {"id": "markdown", "label": "Markdown"}
  ],
  "destination": "notecraft",
  "timeout_s": 30
}"#;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Save,
    Discard,
    Rerecord,
}

impl Action {
    fn name(self) -> &'static str {
        match self {
            Action::Save => "save",
            Action::Discard => "discard",
            Action::Rerecord => "rerecord",
        }
    }
}

/// One entry of the `destinations` list: the id reported back, and the label on the pill.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Dest {
    pub id: String,
    pub label: String,
}

/// Where the note goes, as the preview knows it.
#[derive(Debug, Clone, PartialEq)]
pub enum Target {
    /// Nothing to show: no `destinations`, and no static `destination` label either.
    None,
    /// A payload without `destinations`: its `destination` string is only a label to display,
    /// not a choice. Nothing is reported back, because there is no id to name.
    Label(String),
    /// `destinations` entries with the selected index. One entry is shown statically; two or
    /// more make the header pill a picker.
    List { options: Vec<Dest>, selected: usize },
}

impl Target {
    /// The label shown in the header, if any.
    pub fn label(&self) -> Option<&str> {
        match self {
            Target::None => None,
            Target::Label(label) => Some(label),
            Target::List { options, selected } => {
                options.get(*selected).map(|dest| dest.label.as_str())
            }
        }
    }

    /// True when there is more than one destination, i.e. something to pick.
    pub fn is_picker(&self) -> bool {
        matches!(self, Target::List { options, .. } if options.len() > 1)
    }

    /// The id reported on stdout; `None` when the payload named no destinations.
    pub fn selected_id(&self) -> Option<&str> {
        match self {
            Target::List { options, selected } => {
                options.get(*selected).map(|dest| dest.id.as_str())
            }
            _ => None,
        }
    }

    /// Move to the next destination, wrapping around. False when there is nothing to pick.
    pub fn cycle(&mut self) -> bool {
        match self {
            Target::List { options, selected } if options.len() > 1 => {
                *selected = (*selected + 1) % options.len();
                true
            }
            _ => false,
        }
    }
}

#[derive(Debug, Clone)]
struct Preview {
    text: String,
    chips: Vec<String>,
    target: Target,
    /// `None` disables the idle auto-save.
    timeout_s: Option<f64>,
}

impl Default for Preview {
    fn default() -> Self {
        Self {
            text: String::new(),
            chips: Vec::new(),
            target: Target::None,
            timeout_s: Some(DEFAULT_TIMEOUT_S),
        }
    }
}

pub struct State {
    pub note: TextEdit,
    pub chips: Vec<String>,
    pub target: Target,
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
        target: preview.target,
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

    /// Select the next destination. Returns whether anything changed, so a key handler knows
    /// whether it consumed the key.
    pub fn cycle_destination(&mut self) -> bool {
        self.touch();
        self.target.cycle()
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
    let destination = s.target.selected_id().map(str::to_owned);
    emit(action, &text, destination.as_deref());
    if let Some(handle) = &s.handle {
        handle.hide();
    }
    // `tx.quit()` alone ends a headless run but does not stop the live host app on X11, so the
    // host's own handle is asked as well (harmless everywhere else).
    if let Some(app) = &s.app {
        app.quit();
    }
    tx.quit();
}

/// The one stdout line for an answer: `action`, `text` (save only) and, when the payload named
/// destinations, the selected `destination` id.
fn answer_line(action: Action, text: &str, destination: Option<&str>) -> String {
    // Keys keep insertion order (serde_json's `preserve_order`): action, destination, text —
    // the same shape the README shows.
    let mut answer = Map::new();
    answer.insert("action".into(), json!(action.name()));
    if let Some(id) = destination {
        answer.insert("destination".into(), json!(id));
    }
    if action == Action::Save {
        answer.insert("text".into(), json!(text));
    }
    Value::Object(answer).to_string()
}

fn emit(action: Action, text: &str, destination: Option<&str>) {
    let line = answer_line(action, text, destination);
    let mut out = std::io::stdout().lock();
    let _ = out.write_all(line.as_bytes());
    let _ = out.write_all(b"\n");
    let _ = out.flush();
}

/// Keys seen before the focused control (`Escape` would otherwise blur the field first, and
/// `Ctrl+R` / `Ctrl+D` are never the field's to handle), so one press acts at once.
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
        Key::Command('d') if ev.mods.cmd => s.cycle_destination(),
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
        Key::Command('d') if ev.mods.cmd => s.cycle_destination(),
        _ => false,
    }
}

/// Windows-only fallback that forces the preview card to the foreground.
///
/// The daemon spawns this process in the background, so Windows' foreground lock refuses
/// Rune's `SetForegroundWindow` from `request_keys` whenever the tray's `ASFW_ANY` grant has
/// lapsed (Windows revokes it on the next user input). A card that appears without keyboard
/// focus sends Enter/Esc/Ctrl+R to the previous app until clicked. Retry briefly: a direct
/// `AllowSetForegroundWindow` + `SetForegroundWindow`, then — if that is refused — attach to the
/// current foreground thread's input queue (`AttachThreadInput`) and bring the card to the
/// top/focus it. Stop as soon as the card owns the foreground, or after ~0.8 s so a user who
/// clicks elsewhere after the card is up is not fought.
#[cfg(windows)]
mod win_focus {
    use std::fs::OpenOptions;
    use std::io::Write;
    use std::sync::Mutex;
    use std::time::Duration;

    use windows_sys::core::BOOL;
    use windows_sys::Win32::Foundation::{HWND, LPARAM};
    use windows_sys::Win32::System::Threading::{
        AttachThreadInput, GetCurrentProcessId, GetCurrentThreadId,
    };
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::SetFocus;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, BringWindowToTop, EnumWindows, GetForegroundWindow,
        GetWindowThreadProcessId, IsWindowVisible, SetForegroundWindow,
    };

    use super::Tx;

    /// Delay between attempts, and the cap (~0.8 s) after which the overlay gives up.
    const ATTEMPT_EVERY: Duration = Duration::from_millis(70);
    const MAX_ATTEMPTS: u32 = 12;

    struct Progress {
        attempts: u32,
        done: bool,
        /// Frame clock at which the next attempt is due.
        next_at: f64,
    }

    static PROGRESS: Mutex<Progress> = Mutex::new(Progress {
        attempts: 0,
        done: false,
        next_at: 0.0,
    });

    /// Called from `poll` on every frame while the card is up (`!s.done`).
    pub(super) fn poll(t: f64, tx: &mut Tx) {
        // The tooling CLI (`--snap`, `--script`, ...) runs headlessly; nothing to focus.
        if std::env::args_os().len() > 1 {
            return;
        }
        let attempt = {
            let mut progress = PROGRESS.lock().unwrap_or_else(|e| e.into_inner());
            if progress.done || progress.attempts >= MAX_ATTEMPTS || t < progress.next_at {
                return;
            }
            progress.attempts += 1;
            progress.attempts
        };
        let focused = attempt_foreground(attempt);
        let mut progress = PROGRESS.lock().unwrap_or_else(|e| e.into_inner());
        if focused {
            progress.done = true;
        } else if progress.attempts < MAX_ATTEMPTS {
            progress.next_at = t + ATTEMPT_EVERY.as_secs_f64();
            tx.wake_after(ATTEMPT_EVERY);
        }
    }

    /// One attempt to make this process's visible top-level window the foreground window.
    fn attempt_foreground(attempt: u32) -> bool {
        let pid = unsafe { GetCurrentProcessId() };
        let Some(hwnd) = find_visible_window(pid) else {
            log_attempt(
                attempt,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                false,
                false,
                false,
            );
            return false;
        };

        let fg_before = unsafe { GetForegroundWindow() };
        if fg_before == hwnd {
            log_attempt(attempt, hwnd, fg_before, fg_before, false, false, true);
            return true;
        }

        // Direct attempt: Rune tries this too, but its `request_keys` gives up as soon as
        // `AllowSetForegroundWindow` is refused, before `SetForegroundWindow` is even called.
        let direct = unsafe { AllowSetForegroundWindow(pid) } != 0;
        if direct {
            unsafe { SetForegroundWindow(hwnd) };
        }
        let fg_direct = unsafe { GetForegroundWindow() };
        if fg_direct == hwnd {
            log_attempt(attempt, hwnd, fg_before, fg_direct, false, direct, true);
            return true;
        }

        // Attach to the current foreground thread's input queue: an attached thread is
        // allowed to set the foreground window and focus.
        let cur_tid = unsafe { GetCurrentThreadId() };
        let fg_tid = if fg_direct.is_null() {
            0
        } else {
            unsafe { GetWindowThreadProcessId(fg_direct, std::ptr::null_mut()) }
        };
        let mut attached = false;
        if fg_tid != 0 && fg_tid != cur_tid {
            attached = unsafe { AttachThreadInput(fg_tid, cur_tid, 1) } != 0;
            if attached {
                unsafe {
                    BringWindowToTop(hwnd);
                    SetForegroundWindow(hwnd);
                    SetFocus(hwnd);
                    AttachThreadInput(fg_tid, cur_tid, 0);
                }
            }
        }
        let fg_after = unsafe { GetForegroundWindow() };
        let focused = fg_after == hwnd;
        log_attempt(
            attempt, hwnd, fg_before, fg_after, attached, direct, focused,
        );
        focused
    }

    /// Find this process's visible top-level window (the preview card).
    fn find_visible_window(pid: u32) -> Option<HWND> {
        struct Find {
            pid: u32,
            found: HWND,
        }
        unsafe extern "system" fn enum_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
            let find = unsafe { &mut *(lparam as *mut Find) };
            let mut window_pid = 0u32;
            unsafe { GetWindowThreadProcessId(hwnd, &mut window_pid) };
            if window_pid == find.pid && unsafe { IsWindowVisible(hwnd) } != 0 {
                find.found = hwnd;
                return 0;
            }
            1
        }

        let mut find = Find {
            pid,
            found: std::ptr::null_mut(),
        };
        let _ = unsafe {
            EnumWindows(
                Some(enum_proc),
                (&raw mut find) as *mut std::ffi::c_void as LPARAM,
            )
        };
        (!find.found.is_null()).then_some(find.found)
    }

    /// With `PUSHNOTE_FOCUS_LOG=<path>` set, append one line per attempt for diagnosis.
    fn log_attempt(
        attempt: u32,
        hwnd: HWND,
        fg_before: HWND,
        fg_after: HWND,
        attached: bool,
        direct: bool,
        focused: bool,
    ) {
        let Some(path) = std::env::var_os("PUSHNOTE_FOCUS_LOG") else {
            return;
        };
        if path.is_empty() {
            return;
        }
        if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
            let _ = writeln!(
                file,
                "attempt={attempt} hwnd=0x{:x} fg_before=0x{:x} fg_after=0x{:x} attached={attached} direct={direct} focused={focused}",
                hwnd as usize, fg_before as usize, fg_after as usize
            );
        }
    }
}

/// Frame clock and the idle auto-save timer.
fn poll(s: &mut State, t: f64, tx: &mut Tx) -> bool {
    s.now = t;
    if s.done {
        return false;
    }
    #[cfg(windows)]
    win_focus::poll(t, tx);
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
    rune::set_app_id("pushnote-overlay");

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
                        return Err(format!("`chips` must be an array of strings, got {other}"));
                    }
                }
            }
        }
        Some(other) => return Err(format!("`chips` must be an array of strings, got {other}")),
    }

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
        target: parse_target(object)?,
        timeout_s,
    })
}

/// Read `destinations` and `destination`.
///
/// With `destinations`, `destination` is the id to start on (unknown or missing → the first
/// entry). Without it, `destination` is the old static label, shown as-is and not reported
/// back. An empty `destinations` array hides the destination entirely.
fn parse_target(object: &Map<String, Value>) -> Result<Target, String> {
    let requested = match object.get("destination") {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) => Some(text.trim()),
        Some(other) => return Err(format!("`destination` must be a string, got {other}")),
    };

    let items = match object.get("destinations") {
        None | Some(Value::Null) => {
            return Ok(match requested {
                Some(label) if !label.is_empty() => Target::Label(label.to_owned()),
                _ => Target::None,
            });
        }
        Some(Value::Array(items)) => items,
        Some(other) => return Err(format!("`destinations` must be an array, got {other}")),
    };

    let mut options = Vec::with_capacity(items.len());
    for item in items {
        let entry = item
            .as_object()
            .ok_or_else(|| format!("each `destinations` entry must be an object, got {item}"))?;
        let id = match entry.get("id") {
            None | Some(Value::Null) => {
                return Err("each `destinations` entry needs a string `id`".into());
            }
            Some(Value::String(id)) if !id.trim().is_empty() => id.trim().to_owned(),
            Some(Value::String(_)) => {
                return Err("a `destinations` entry has an empty `id`".into());
            }
            Some(other) => return Err(format!("destination `id` must be a string, got {other}")),
        };
        let label = match entry.get("label") {
            None | Some(Value::Null) => id.clone(),
            Some(Value::String(label)) if !label.trim().is_empty() => label.trim().to_owned(),
            Some(Value::String(_)) => id.clone(),
            Some(other) => {
                return Err(format!("destination `label` must be a string, got {other}"));
            }
        };
        options.push(Dest { id, label });
    }

    if options.is_empty() {
        return Ok(Target::None);
    }
    let selected = requested
        .and_then(|want| options.iter().position(|dest| dest.id == want))
        .unwrap_or(0);
    Ok(Target::List { options, selected })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn target_of(payload: &str) -> Target {
        parse_preview(payload).unwrap().target
    }

    #[test]
    fn parses_the_documented_payload() {
        let p = parse_preview(
            r#"{"text":"hello \u2014 world","chips":["repo `pushnote`"],
               "destinations":[{"id":"notecraft","label":"Notecraft"},{"id":"anchor","label":"Anchor"}],
               "destination":"anchor","timeout_s":30,"extra":1}"#,
        )
        .unwrap();
        assert_eq!(p.text, "hello — world");
        assert_eq!(p.chips, vec!["repo `pushnote`".to_owned()]);
        assert_eq!(p.target.label(), Some("Anchor"));
        assert_eq!(p.target.selected_id(), Some("anchor"));
        assert!(p.target.is_picker());
        assert_eq!(p.timeout_s, Some(30.0));
    }

    #[test]
    fn tolerates_missing_fields() {
        let p = parse_preview("{}").unwrap();
        assert!(p.text.is_empty() && p.chips.is_empty());
        assert_eq!(p.target, Target::None);
        assert_eq!(p.timeout_s, Some(DEFAULT_TIMEOUT_S));
        let p = parse_preview(r#"{"timeout_s":0}"#).unwrap();
        assert_eq!(p.timeout_s, None);
    }

    #[test]
    fn destination_selection_falls_back_to_the_first_entry() {
        let list = r#"[{"id":"a","label":"A"},{"id":"b","label":"B"},{"id":"c","label":"C"}]"#;
        // Unknown id, and a missing one, both start on the first entry.
        for payload in [
            format!(r#"{{"destinations":{list},"destination":"nope"}}"#),
            format!(r#"{{"destinations":{list}}}"#),
        ] {
            let target = target_of(&payload);
            assert_eq!(target.selected_id(), Some("a"));
            assert_eq!(target.label(), Some("A"));
        }
        // A label-less entry shows its id.
        let target = target_of(r#"{"destinations":[{"id":"md"}]}"#);
        assert_eq!(target.label(), Some("md"));
    }

    #[test]
    fn cycling_wraps_around_and_needs_two_entries() {
        let mut target = target_of(
            r#"{"destinations":[{"id":"a","label":"A"},{"id":"b","label":"B"},{"id":"c","label":"C"}],"destination":"a"}"#,
        );
        assert!(target.cycle());
        assert_eq!(target.selected_id(), Some("b"));
        assert!(target.cycle());
        assert_eq!(target.selected_id(), Some("c"));
        assert!(target.cycle());
        assert_eq!(target.selected_id(), Some("a"));

        // One entry: shown, reported, but not a picker and not cyclable.
        let mut single = target_of(r#"{"destinations":[{"id":"only","label":"Only"}]}"#);
        assert!(!single.is_picker());
        assert!(!single.cycle());
        assert_eq!(single.selected_id(), Some("only"));
        assert_eq!(single.label(), Some("Only"));

        // Empty list: hidden, nothing reported.
        let mut empty = target_of(r#"{"destinations":[],"destination":"anchor"}"#);
        assert_eq!(empty, Target::None);
        assert!(!empty.cycle());
        assert_eq!(empty.selected_id(), None);
    }

    #[test]
    fn old_payload_without_destinations_shows_a_static_label() {
        let target = target_of(r#"{"text":"x","destination":"Notecraft"}"#);
        assert_eq!(target, Target::Label("Notecraft".to_owned()));
        assert!(!target.is_picker());
        assert_eq!(target.selected_id(), None);
        assert_eq!(
            target_of(r#"{"text":"x","destination":"  "}"#),
            Target::None
        );
    }

    #[test]
    fn rejects_wrong_shapes() {
        for bad in [
            "[]",
            "{",
            r#"{"text":3}"#,
            r#"{"chips":"a"}"#,
            r#"{"chips":[1]}"#,
            r#"{"destination":true}"#,
            r#"{"timeout_s":"30"}"#,
            r#"{"destinations":"notecraft"}"#,
            r#"{"destinations":[1]}"#,
            r#"{"destinations":[{"label":"No id"}]}"#,
            r#"{"destinations":[{"id":"","label":"Empty"}]}"#,
            r#"{"destinations":[{"id":7}]}"#,
            r#"{"destinations":[{"id":"a","label":7}]}"#,
        ] {
            assert!(parse_preview(bad).is_err(), "should reject {bad}");
        }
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
        let parse = |line: &str| serde_json::from_str::<Value>(line).unwrap();
        assert_eq!(
            parse(&answer_line(
                Action::Save,
                "a \"quoted\"\nline",
                Some("anchor")
            )),
            json!({"action": "save", "text": "a \"quoted\"\nline", "destination": "anchor"})
        );
        assert_eq!(
            parse(&answer_line(Action::Discard, "ignored", Some("anchor"))),
            json!({"action": "discard", "destination": "anchor"})
        );
        assert_eq!(
            parse(&answer_line(Action::Rerecord, "ignored", Some("anchor"))),
            json!({"action": "rerecord", "destination": "anchor"})
        );
        // No named destinations: the key is left out, and text only rides on a save.
        assert_eq!(
            parse(&answer_line(Action::Save, "hi", None)),
            json!({"action": "save", "text": "hi"})
        );
        assert_eq!(
            parse(&answer_line(Action::Discard, "hi", None)),
            json!({"action": "discard"})
        );
        assert_eq!(
            answer_line(Action::Save, "line\nbreak", None)
                .lines()
                .count(),
            1
        );
    }
}
