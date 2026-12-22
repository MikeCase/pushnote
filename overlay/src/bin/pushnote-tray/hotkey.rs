//! The tray's global shortcut: an X11 `XGrabKey` listener for the toggle accelerator.
//!
//! The accelerator grammar matches the daemon's `parse_accelerator` in `src/pushnote/config.py`:
//! `+`-separated modifiers (Ctrl/Control, Alt, Shift, Meta/Super/Win; duplicates collapse) followed
//! by one key token (a single printable character, Space, Enter/Return, Tab, Esc/Escape,
//! Backspace, Delete, Insert, Home, End, PageUp, PageDown, Up, Down, Left, Right, F1–F24). At
//! least one modifier is required; an empty string disables the shortcut.
//!
//! The X11 work runs on its own thread: it owns the connection, installs and removes grabs when the
//! worker sends a new accelerator, and reports the grab state back as [`HotkeyStatus`] jobs. A
//! press sends [`Job::Toggle`] to the worker (which talks to the daemon), so the X event loop never
//! waits on a socket. Linux/X11 only; with no display the thread logs and reports "no X11 display".

use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use x11rb::connection::Connection;
use x11rb::errors::ReplyError;
use x11rb::protocol::xproto::{
    ConnectionExt, GrabMode, Keycode, Keysym, ModMask, Window,
};
use x11rb::protocol::{ErrorKind, Event};
use x11rb::rust_connection::RustConnection;

use crate::model::HotkeyStatus;
use crate::state::Job;

/// The default accelerator, matching the daemon's `DEFAULT_HOTKEY`.
pub const DEFAULT_ACCELERATOR: &str = "Meta+Alt+N";
/// The inline error for a shortcut that doesn't parse (the same idea as the daemon's HOTKEY_ERROR).
pub const HOTKEY_HINT: &str = "Use a shortcut like Ctrl+Alt+N, or clear it to disable.";
/// Shown while recording a shortcut when a key arrives without any modifier.
pub const NEEDS_MODIFIER_HINT: &str = "Include Ctrl, Alt, Shift or Meta.";

/// The `Lock` and `Mod2` (usually NumLock) masks, grabbed alongside the requested modifiers so
/// Caps Lock or Num Lock being on doesn't break the shortcut.
const LOCK_MASK: u8 = 1 << 1;
const MOD2_MASK: u8 = 1 << 4;
const LOCK_VARIANTS: [u8; 4] = [0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK];

/// How long after a release a matching press still counts as X11 auto-repeat (X sends
/// Release+Press pairs while a key is held).
const REPEAT_HOLD_MS: u64 = 60;
/// How often the X thread drains commands and X events.
const POLL_EVERY: Duration = Duration::from_millis(10);

// ---------------------------------------------------------------- accelerator grammar

/// The modifiers of an accelerator.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub struct Mods {
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    pub meta: bool,
}

impl Mods {
    pub fn is_empty(self) -> bool {
        !(self.ctrl || self.alt || self.shift || self.meta)
    }
}

/// A parsed shortcut: at least one modifier plus one canonical key token.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Accelerator {
    pub mods: Mods,
    /// Canonical key token, for example `N`, `/`, `Space`, `Escape`, `F9`.
    pub key: String,
}

fn modifier_alias(low: &str) -> Option<fn(&mut Mods)> {
    match low {
        "ctrl" | "control" => Some(|mods: &mut Mods| mods.ctrl = true),
        "alt" => Some(|mods: &mut Mods| mods.alt = true),
        "shift" => Some(|mods: &mut Mods| mods.shift = true),
        "meta" | "super" | "win" => Some(|mods: &mut Mods| mods.meta = true),
        _ => None,
    }
}

/// A canonical key token for a name (`space`, `esc`, `pageup`, `f9`, …) or one printable
/// character (letters uppercased). Mirrors the daemon's `_canonical_key`.
pub fn canonical_key(token: &str) -> Option<String> {
    let low = token.to_ascii_lowercase();
    let named = match low.as_str() {
        "space" => Some("Space"),
        "enter" | "return" => Some("Enter"),
        "tab" => Some("Tab"),
        "escape" | "esc" => Some("Escape"),
        "backspace" => Some("Backspace"),
        "delete" => Some("Delete"),
        "insert" => Some("Insert"),
        "home" => Some("Home"),
        "end" => Some("End"),
        "pageup" => Some("PageUp"),
        "pagedown" => Some("PageDown"),
        "up" => Some("Up"),
        "down" => Some("Down"),
        "left" => Some("Left"),
        "right" => Some("Right"),
        _ => None,
    };
    if let Some(name) = named {
        return Some(name.to_owned());
    }
    if let Some(rest) = low.strip_prefix('f')
        && let Ok(number) = rest.parse::<u8>()
        && (1..=24).contains(&number)
        && rest == number.to_string()
    {
        return Some(format!("F{number}"));
    }
    let mut chars = token.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) if !c.is_control() && !c.is_whitespace() => {
            Some(c.to_uppercase().collect())
        }
        _ => None,
    }
}

/// Parse an accelerator string. An empty string is "disabled" and not an accelerator, so this
/// returns `None` for it (use [`validate`] for the whole config value).
pub fn parse(text: &str) -> Option<Accelerator> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    let parts: Vec<&str> = text.split('+').map(str::trim).collect();
    if parts.len() < 2 || parts.iter().any(|part| part.is_empty()) {
        return None;
    }
    let mut mods = Mods::default();
    let mut key: Option<String> = None;
    for (index, part) in parts.iter().enumerate() {
        let low = part.to_ascii_lowercase();
        if let Some(apply) = modifier_alias(&low) {
            if key.is_some() {
                return None;
            }
            apply(&mut mods);
            continue;
        }
        if key.is_some() || index != parts.len() - 1 {
            return None;
        }
        key = Some(canonical_key(part)?);
    }
    let key = key?;
    if mods.is_empty() {
        return None;
    }
    Some(Accelerator { mods, key })
}

/// Validate the config value: empty disables the hotkey; anything else must parse.
pub fn validate(text: &str) -> Result<(), &'static str> {
    let text = text.trim();
    if text.is_empty() || parse(text).is_some() {
        Ok(())
    } else {
        Err(HOTKEY_HINT)
    }
}

/// The canonical accelerator string for a recorded chord: modifiers and a key token.
pub fn format(mods: Mods, key: &str) -> Option<String> {
    if mods.is_empty() {
        return None;
    }
    let key = canonical_key(key)?;
    Some(Accelerator { mods, key }.display())
}

impl Accelerator {
    /// Canonical text, in the order the UI and the recorded shortcuts use:
    /// Ctrl, Meta, Alt, Shift, then the key (`Meta+Alt+N`, `Ctrl+Shift+Space`).
    pub fn display(&self) -> String {
        let mut parts: Vec<String> = Vec::with_capacity(5);
        if self.mods.ctrl {
            parts.push("Ctrl".into());
        }
        if self.mods.meta {
            parts.push("Meta".into());
        }
        if self.mods.alt {
            parts.push("Alt".into());
        }
        if self.mods.shift {
            parts.push("Shift".into());
        }
        parts.push(self.key.clone());
        parts.join("+")
    }

    /// The pieces shown as keycaps: the modifiers in display order, then the key.
    pub fn keycaps(&self) -> Vec<String> {
        let mut parts: Vec<String> = Vec::with_capacity(5);
        if self.mods.ctrl {
            parts.push("Ctrl".into());
        }
        if self.mods.meta {
            parts.push("Meta".into());
        }
        if self.mods.alt {
            parts.push("Alt".into());
        }
        if self.mods.shift {
            parts.push("Shift".into());
        }
        parts.push(self.key.clone());
        parts
    }

    /// X11 modifier masks: Ctrl → ControlMask, Alt → Mod1Mask, Shift → ShiftMask, Meta → Mod4Mask.
    pub fn modifier_mask(&self) -> u8 {
        let mut mask = 0u8;
        if self.mods.ctrl {
            mask |= 1 << 2;
        }
        if self.mods.alt {
            mask |= 1 << 3;
        }
        if self.mods.shift {
            mask |= 1 << 0;
        }
        if self.mods.meta {
            mask |= 1 << 6;
        }
        mask
    }

    /// The X11 keysym for the key token. Named keys use their X11 keysyms; a single ASCII
    /// character maps to its uppercase code (the Latin-1 keysym range); other characters use the
    /// Unicode keysym convention `0x01000000 | codepoint`.
    pub fn keysym(&self) -> Keysym {
        match self.key.as_str() {
            "Space" => 0x0020,
            "Enter" => 0xFF0D,
            "Tab" => 0xFF09,
            "Escape" => 0xFF1B,
            "Backspace" => 0xFF08,
            "Delete" => 0xFFFF,
            "Insert" => 0xFF63,
            "Home" => 0xFF50,
            "End" => 0xFF57,
            "PageUp" => 0xFF55,
            "PageDown" => 0xFF56,
            "Up" => 0xFF52,
            "Down" => 0xFF54,
            "Left" => 0xFF51,
            "Right" => 0xFF53,
            other => {
                if let Some(number) = other
                    .strip_prefix('F')
                    .and_then(|rest| rest.parse::<u8>().ok())
                    .filter(|number| (1..=24).contains(number))
                {
                    0xFFBE + Keysym::from(number - 1)
                } else {
                    let mut chars = other.chars();
                    match (chars.next(), chars.next()) {
                        (Some(c), None) if c.is_ascii() => Keysym::from(c.to_ascii_uppercase()),
                        (Some(c), None) => 0x0100_0000 | (c as Keysym),
                        _ => 0,
                    }
                }
            }
        }
    }
}

/// Find the keycode for `target` in an X11 keyboard mapping (`keysyms_per_keycode` symbols per
/// keycode, starting at `first_keycode`). Columns 0 and 1 (unshifted and shifted) win over later
/// columns. Uppercase ASCII letters also match their lowercase keysym.
pub fn find_keycode(
    keysyms: &[Keysym],
    first_keycode: Keycode,
    keysyms_per_keycode: usize,
    target: Keysym,
) -> Option<Keycode> {
    if target == 0 || keysyms_per_keycode == 0 || keysyms.is_empty() {
        return None;
    }
    let mut candidates = vec![target];
    if (Keysym::from(b'A')..=Keysym::from(b'Z')).contains(&target) {
        candidates.push(target + 32);
    }
    let mut fallback: Option<Keycode> = None;
    for (index, column) in keysyms.chunks(keysyms_per_keycode).enumerate() {
        for candidate in &candidates {
            if let Some(col) = column.iter().position(|&ks| ks == *candidate) {
                let Some(keycode) = u8::try_from(index)
                    .ok()
                    .and_then(|offset| first_keycode.checked_add(offset))
                else {
                    continue;
                };
                if col <= 1 {
                    return Some(keycode);
                }
                fallback.get_or_insert(keycode);
            }
        }
    }
    fallback
}

// ---------------------------------------------------------------- press debounce

/// Keeps a held key from firing more than once: X11 auto-repeat is a release+press pair (or
/// repeated presses) for the same physical hold. A release only ends the hold after
/// [`REPEAT_HOLD_MS`] passes without another press, so a real second tap still counts.
#[derive(Debug, Default)]
pub struct Debounce {
    pressed: bool,
    released_at: Option<u64>,
}

impl Debounce {
    /// A KeyPress: true when it starts a new physical press, false while the key is held.
    pub fn press(&mut self) -> bool {
        if self.pressed {
            // Auto-repeat: the release before this press was not a real release.
            self.released_at = None;
            return false;
        }
        self.pressed = true;
        self.released_at = None;
        true
    }

    /// A KeyRelease at `now_ms` (milliseconds on any monotonic clock).
    pub fn release(&mut self, now_ms: u64) {
        if self.pressed && self.released_at.is_none() {
            self.released_at = Some(now_ms);
        }
    }

    /// Called regularly with the clock: ends the hold once a release is old enough that a repeat
    /// press would have arrived by now.
    pub fn tick(&mut self, now_ms: u64) {
        if let Some(released) = self.released_at
            && now_ms.saturating_sub(released) >= REPEAT_HOLD_MS
        {
            self.pressed = false;
            self.released_at = None;
        }
    }

}

// ---------------------------------------------------------------- X11 listener

enum Command {
    /// Grab `accelerator` (`""` means disabled), replacing any previous grab.
    Set(String),
    /// Ungrab and close the X connection.
    Stop,
}

/// The handle the worker (or the tray's quit path) uses to steer the X11 listener thread.
#[derive(Clone)]
pub struct Hotkey {
    tx: Sender<Command>,
    join: Arc<Mutex<Option<JoinHandle<()>>>>,
}

impl Hotkey {
    /// Ask the listener to grab `accelerator`, or to grab nothing when it is empty.
    pub fn set(&self, accelerator: &str) {
        let _ = self.tx.send(Command::Set(accelerator.trim().to_owned()));
    }

    /// Ungrab and close the X connection. Safe to call more than once.
    pub fn stop(&self) {
        let _ = self.tx.send(Command::Stop);
        let handle = self
            .join
            .lock()
            .ok()
            .and_then(|mut guard| guard.take());
        if let Some(handle) = handle {
            let _ = handle.join();
        }
    }
}

/// Start the hotkey listener thread. It reports its state by sending
/// [`Job::HotkeyStatus`] to `jobs`, and presses by sending [`Job::Toggle`].
pub fn spawn(jobs: Sender<Job>) -> Hotkey {
    let (tx, rx) = channel::<Command>();
    let join = Arc::new(Mutex::new(None));
    let slot = join.clone();
    let spawned = thread::Builder::new()
        .name("pushnote-tray-hotkey".into())
        .spawn(move || run(rx, jobs));
    match spawned {
        Ok(handle) => {
            if let Ok(mut guard) = slot.lock() {
                *guard = Some(handle);
            }
        }
        Err(err) => {
            eprintln!("pushnote-tray: hotkey unavailable: couldn't start the listener ({err})");
        }
    }
    Hotkey { tx, join }
}

fn send_status(jobs: &Sender<Job>, status: HotkeyStatus) {
    let _ = jobs.send(Job::HotkeyStatus(status));
}

/// The message for a missing display; also used as the status reason.
const NO_DISPLAY: &str = "no X11 display";

fn run(rx: Receiver<Command>, jobs: Sender<Job>) {
    let (conn, screen_num) = match x11rb::connect(None) {
        Ok(connected) => connected,
        Err(err) => {
            eprintln!("pushnote-tray: hotkey unavailable: {NO_DISPLAY} ({err})");
            send_status(&jobs, HotkeyStatus::Unavailable(NO_DISPLAY.into()));
            // Stay available for Stop; every Set just repeats the reason.
            while let Ok(command) = rx.recv() {
                match command {
                    Command::Set(_) => {
                        send_status(&jobs, HotkeyStatus::Unavailable(NO_DISPLAY.into()));
                    }
                    Command::Stop => break,
                }
            }
            return;
        }
    };
    let root = conn
        .setup()
        .roots
        .get(screen_num)
        .or_else(|| conn.setup().roots.first())
        .map(|screen| screen.root);
    let Some(root) = root else {
        eprintln!("pushnote-tray: hotkey unavailable: {NO_DISPLAY} (no screens)");
        send_status(&jobs, HotkeyStatus::Unavailable(NO_DISPLAY.into()));
        return;
    };
    run_x11(&conn, root, rx, jobs);
}

struct Grabbed {
    accel: Accelerator,
    keycode: Keycode,
    base_mask: u8,
}

fn run_x11(conn: &RustConnection, root: Window, rx: Receiver<Command>, jobs: Sender<Job>) {
    let mut current: Option<Grabbed> = None;
    let mut debounce = Debounce::default();
    let start = Instant::now();
    loop {
        // Commands from the worker: grab a new accelerator, or stop.
        loop {
            match rx.try_recv() {
                Ok(Command::Set(accelerator)) => {
                    if let Some(old) = current.take() {
                        ungrab(conn, root, &old);
                    }
                    let status = match install_grab(conn, root, &accelerator) {
                        Ok(Some(grabbed)) => {
                            let status = HotkeyStatus::Active(grabbed.accel.display());
                            current = Some(grabbed);
                            status
                        }
                        Ok(None) => HotkeyStatus::Disabled,
                        Err(reason) => {
                            eprintln!("pushnote-tray: hotkey unavailable: {reason}");
                            HotkeyStatus::Unavailable(reason)
                        }
                    };
                    send_status(&jobs, status);
                }
                Ok(Command::Stop) => {
                    if let Some(old) = current.take() {
                        ungrab(conn, root, &old);
                    }
                    let _ = conn.flush();
                    return;
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    if let Some(old) = current.take() {
                        ungrab(conn, root, &old);
                    }
                    let _ = conn.flush();
                    return;
                }
            }
        }

        // X events: KeyPress/KeyRelease for the grabbed keycode, debounced per physical press.
        loop {
            match conn.poll_for_event() {
                Ok(Some(Event::KeyPress(event))) => {
                    if current
                        .as_ref()
                        .is_some_and(|grabbed| event.detail == grabbed.keycode)
                        && debounce.press()
                    {
                        let _ = jobs.send(Job::Toggle);
                    }
                }
                Ok(Some(Event::KeyRelease(event))) => {
                    if current
                        .as_ref()
                        .is_some_and(|grabbed| event.detail == grabbed.keycode)
                    {
                        debounce.release(start.elapsed().as_millis() as u64);
                    }
                }
                Ok(Some(_)) => {}
                Ok(None) => break,
                Err(err) => {
                    eprintln!("pushnote-tray: hotkey unavailable: X11 connection lost ({err})");
                    send_status(
                        &jobs,
                        HotkeyStatus::Unavailable("X11 connection lost".into()),
                    );
                    return;
                }
            }
        }
        debounce.tick(start.elapsed().as_millis() as u64);
        let _ = conn.flush();
        thread::sleep(POLL_EVERY);
    }
}

/// Grab `accelerator` on `root` (empty string: nothing). Returns `Ok(None)` when disabled.
fn install_grab(
    conn: &RustConnection,
    root: Window,
    accelerator: &str,
) -> Result<Option<Grabbed>, String> {
    let accelerator = accelerator.trim();
    if accelerator.is_empty() {
        return Ok(None);
    }
    let accel = parse(accelerator).ok_or_else(|| format!("invalid shortcut \"{accelerator}\""))?;
    let keycode = keycode_for(conn, &accel)
        .ok_or_else(|| format!("no key for {} on this keyboard", accel.display()))?;
    let base_mask = accel.modifier_mask();
    let mut grabbed_extras: Vec<u8> = Vec::with_capacity(LOCK_VARIANTS.len());
    for extra in LOCK_VARIANTS {
        let modifiers = ModMask::from(base_mask | extra);
        let cookie = match conn.grab_key(
            false,
            root,
            modifiers,
            keycode,
            GrabMode::ASYNC,
            GrabMode::ASYNC,
        ) {
            Ok(cookie) => cookie,
            Err(err) => {
                release_grab(conn, root, base_mask, keycode, &grabbed_extras);
                return Err(format!("X11 connection error ({err})"));
            }
        };
        match cookie.check() {
            Ok(()) => grabbed_extras.push(extra),
            Err(err) => {
                release_grab(conn, root, base_mask, keycode, &grabbed_extras);
                return Err(grab_error_reason(&accel, &err));
            }
        }
    }
    Ok(Some(Grabbed {
        accel,
        keycode,
        base_mask,
    }))
}

fn keycode_for(conn: &RustConnection, accel: &Accelerator) -> Option<Keycode> {
    let setup = conn.setup();
    let first = setup.min_keycode;
    let count = setup.max_keycode.saturating_sub(first).saturating_add(1);
    let reply = conn
        .get_keyboard_mapping(first, count)
        .ok()?
        .reply()
        .ok()?;
    find_keycode(
        &reply.keysyms,
        first,
        usize::from(reply.keysyms_per_keycode),
        accel.keysym(),
    )
}

fn grab_error_reason(accel: &Accelerator, err: &ReplyError) -> String {
    match err {
        ReplyError::X11Error(error) if error.error_kind == ErrorKind::Access => {
            format!("{} is already taken by another app", accel.display())
        }
        ReplyError::X11Error(error) => {
            format!("X11 refused {} ({:?})", accel.display(), error.error_kind)
        }
        ReplyError::ConnectionError(err) => format!("X11 connection error ({err})"),
    }
}

fn ungrab(conn: &RustConnection, root: Window, grabbed: &Grabbed) {
    release_grab(conn, root, grabbed.base_mask, grabbed.keycode, &LOCK_VARIANTS);
    let _ = conn.flush();
}

fn release_grab(
    conn: &RustConnection,
    root: Window,
    base_mask: u8,
    keycode: Keycode,
    extras: &[u8],
) {
    for extra in extras {
        let _ = conn.ungrab_key(keycode, root, ModMask::from(base_mask | *extra));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mods(ctrl: bool, alt: bool, shift: bool, meta: bool) -> Mods {
        Mods {
            ctrl,
            alt,
            shift,
            meta,
        }
    }

    #[test]
    fn parses_the_grammar_and_normalizes_aliases() {
        let meta_alt = parse("Meta+Alt+N").expect("default");
        assert_eq!(meta_alt.mods, mods(false, true, false, true));
        assert_eq!(meta_alt.key, "N");
        assert_eq!(meta_alt.display(), "Meta+Alt+N");

        let ctrl_alt = parse("Ctrl+Alt+N").expect("ctrl+alt");
        assert_eq!(ctrl_alt.mods, mods(true, true, false, false));
        assert_eq!(ctrl_alt.display(), "Ctrl+Alt+N");
        assert_eq!(ctrl_alt.keycaps(), ["Ctrl", "Alt", "N"]);

        assert_eq!(parse("Shift+F9").expect("f9").keycaps(), ["Shift", "F9"]);
        assert_eq!(
            parse("Ctrl+Shift+Space").expect("space").keycaps(),
            ["Ctrl", "Shift", "Space"]
        );
        assert_eq!(parse("Alt+/").expect("slash").key, "/");
        assert_eq!(parse("Ctrl+Alt+PageDown").expect("page down").key, "PageDown");
        assert_eq!(parse("Meta+F24").expect("f24").key, "F24");

        // Aliases: Super/Win → Meta, Control → Ctrl, Esc/Escape, Return/Enter; whitespace and
        // duplicates collapse; the display order is canonical.
        let alias = parse(" win + alt + n ").expect("aliases");
        assert_eq!(alias.mods, mods(false, true, false, true));
        assert_eq!(alias.display(), "Meta+Alt+N");
        let repeated = parse("Control+Control+Shift+F9").expect("duplicates collapse");
        assert_eq!(repeated.mods, mods(true, false, true, false));
        assert_eq!(repeated.display(), "Ctrl+Shift+F9");
        assert_eq!(parse("super+space").expect("superspace").display(), "Meta+Space");
        assert_eq!(parse("Win+Esc").expect("winesc").display(), "Meta+Escape");
        assert_eq!(parse("Ctrl+Return").expect("return").key, "Enter");
        assert_eq!(parse("Ctrl+Escape").expect("escape").key, "Escape");

        // Every modifier together comes out in display order.
        let all = parse("Shift+Meta+Alt+Ctrl+K").expect("all four");
        assert_eq!(all.display(), "Ctrl+Meta+Alt+Shift+K");
    }

    #[test]
    fn rejects_malformed_accelerators() {
        for bad in [
            "",
            "   ",
            "N",
            "Ctrl",
            "Ctrl+",
            "+A",
            "Ctrl+Alt",
            "Ctrl+Alt+Shift",
            "Ctrl+Alt+Foo",
            "Ctrl+Alt+F25",
            "Ctrl+Alt+F0",
            "Ctrl+Alt+05",
            "Ctrl+N+Alt",
            "Hyper+A",
            "Ctrl+Space+A",
            "Ctrl++A",
            "Ctrl+Alt+AB",
            "Meta+Alt+ ",
        ] {
            assert!(
                parse(bad).is_none(),
                "{bad:?} should not parse (got {:?})",
                parse(bad)
            );
        }
        assert!(validate("").is_ok(), "empty disables the hotkey");
        assert!(validate("   ").is_ok());
        assert!(validate("Ctrl+Alt+N").is_ok());
        assert_eq!(validate("Ctrl+Alt+Nope"), Err(HOTKEY_HINT));
        assert_eq!(validate("N"), Err(HOTKEY_HINT));
    }

    #[test]
    fn formats_recorded_chords() {
        assert_eq!(
            format(mods(true, true, false, false), "n").as_deref(),
            Some("Ctrl+Alt+N")
        );
        assert_eq!(
            format(mods(true, false, true, false), "Space").as_deref(),
            Some("Ctrl+Shift+Space")
        );
        assert_eq!(
            format(mods(false, false, false, true), "9").as_deref(),
            Some("Meta+9")
        );
        assert_eq!(
            format(mods(false, true, false, false), "/").as_deref(),
            Some("Alt+/")
        );
        assert_eq!(
            format(mods(true, false, false, false), "F9").as_deref(),
            Some("Ctrl+F9")
        );
        assert_eq!(
            format(mods(false, false, false, true), "Escape").as_deref(),
            Some("Meta+Escape")
        );
        // A bare key or an unusable token is refused.
        assert_eq!(format(Mods::default(), "N"), None);
        assert_eq!(format(mods(true, false, false, false), "Nope"), None);
        assert_eq!(format(mods(true, false, false, false), ""), None);
        // The default accelerator is its own canonical form.
        let default = parse(DEFAULT_ACCELERATOR).expect("default parses");
        assert_eq!(default.display(), DEFAULT_ACCELERATOR);
    }

    #[test]
    fn maps_keysym_and_modifier_masks() {
        assert_eq!(parse("Meta+Alt+N").unwrap().keysym(), 0x4E);
        assert_eq!(parse("Alt+/").unwrap().keysym(), 0x2F);
        assert_eq!(parse("Ctrl+Space").unwrap().keysym(), 0x20);
        assert_eq!(parse("Ctrl+Esc").unwrap().keysym(), 0xFF1B);
        assert_eq!(parse("Ctrl+Enter").unwrap().keysym(), 0xFF0D);
        assert_eq!(parse("Ctrl+Tab").unwrap().keysym(), 0xFF09);
        assert_eq!(parse("Ctrl+Backspace").unwrap().keysym(), 0xFF08);
        assert_eq!(parse("Ctrl+Delete").unwrap().keysym(), 0xFFFF);
        assert_eq!(parse("Ctrl+Insert").unwrap().keysym(), 0xFF63);
        assert_eq!(parse("Ctrl+Home").unwrap().keysym(), 0xFF50);
        assert_eq!(parse("Ctrl+End").unwrap().keysym(), 0xFF57);
        assert_eq!(parse("Ctrl+PageUp").unwrap().keysym(), 0xFF55);
        assert_eq!(parse("Ctrl+PageDown").unwrap().keysym(), 0xFF56);
        assert_eq!(parse("Ctrl+Left").unwrap().keysym(), 0xFF51);
        assert_eq!(parse("Ctrl+Right").unwrap().keysym(), 0xFF53);
        assert_eq!(parse("Ctrl+Up").unwrap().keysym(), 0xFF52);
        assert_eq!(parse("Ctrl+Down").unwrap().keysym(), 0xFF54);
        assert_eq!(parse("Ctrl+F1").unwrap().keysym(), 0xFFBE);
        assert_eq!(parse("Ctrl+F24").unwrap().keysym(), 0xFFD5);
        assert_eq!(parse("Ctrl+é").unwrap().keysym(), 0x0100_0000 | ('É' as u32));

        // Ctrl→ControlMask (1<<2), Alt→Mod1Mask (1<<3), Shift→ShiftMask (1<<0), Meta→Mod4Mask (1<<6).
        assert_eq!(parse("Ctrl+Alt+N").unwrap().modifier_mask(), (1 << 2) | (1 << 3));
        assert_eq!(parse("Shift+F9").unwrap().modifier_mask(), 1 << 0);
        assert_eq!(parse("Meta+Alt+N").unwrap().modifier_mask(), (1 << 6) | (1 << 3));
        assert_eq!(
            parse("Ctrl+Alt+Shift+Meta+K").unwrap().modifier_mask(),
            (1 << 2) | (1 << 3) | (1 << 0) | (1 << 6)
        );
    }

    #[test]
    fn finds_keycodes_in_a_keyboard_mapping() {
        // Two keycodes (starting at 8): 8 = a/A + more columns; 9 = slash/question.
        let per = 4;
        let keysyms = [
            /* 8 */ 0x61, 0x41, 0xE6, 0x00, // a, A, æ
            /* 9 */ 0x2F, 0x3F, 0x00, 0x00, // slash, question
            /* 10 */ 0x20, 0x20, 0x00, 0x00, // space
            /* 11 */ 0x31, 0x21, 0x00, 0x00, // 1, !
        ];
        assert_eq!(find_keycode(&keysyms, 8, per, 0x41), Some(8), "A matches A");
        assert_eq!(find_keycode(&keysyms, 8, per, 0x61), Some(8), "a matches a");
        assert_eq!(find_keycode(&keysyms, 8, per, 0x2F), Some(9));
        assert_eq!(find_keycode(&keysyms, 8, per, 0x3F), Some(9), "shifted symbol");
        assert_eq!(find_keycode(&keysyms, 8, per, 0x20), Some(10));
        assert_eq!(find_keycode(&keysyms, 8, per, 0x31), Some(11));
        assert_eq!(find_keycode(&keysyms, 8, per, 0x42), None, "B is not mapped");
        assert_eq!(find_keycode(&keysyms, 8, per, 0), None);
        assert_eq!(find_keycode(&[], 8, per, 0x41), None);
        assert_eq!(
            find_keycode(&keysyms, 8, 0, 0x41),
            None,
            "a zero-width mapping finds nothing"
        );

        // An uppercase letter also matches a lowercase-only mapping.
        let lower_only = [0x62, 0x00, 0x00, 0x00]; // b
        assert_eq!(find_keycode(&lower_only, 56, 4, 0x42), Some(56));
    }

    #[test]
    fn debounce_fires_once_per_physical_press() {
        let mut d = Debounce::default();
        assert!(d.press(), "the first press fires");
        assert!(!d.press(), "a repeated press while held is ignored");
        assert!(d.pressed);

        // X11 auto-repeat: Release then Press inside the window keeps the hold and stays silent.
        d.release(100);
        d.tick(159);
        assert!(d.pressed, "59 ms after a release is still inside the window");
        assert!(!d.press(), "the repeat press does not fire");
        d.tick(400);
        assert!(d.pressed, "the repeat press cancelled the release");

        // The real release: after the window the hold ends, so the next press fires again.
        d.release(410);
        d.tick(469);
        assert!(d.pressed, "59 ms is still inside the window");
        d.tick(470);
        assert!(!d.pressed, "60 ms after the release ends the hold");
        assert!(d.press(), "the next physical press fires once");
        assert!(!d.press());
    }
}
