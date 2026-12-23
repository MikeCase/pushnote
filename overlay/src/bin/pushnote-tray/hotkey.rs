//! The tray's global shortcut: a native grab of the toggle accelerator.
//!
//! Linux/X11 uses an `XGrabKey` listener (`x11rb`); Windows uses `RegisterHotKey` on a thread
//! with its own message queue (a `PeekMessageW` loop). Both run on a dedicated thread that
//! installs and removes grabs when the worker sends a new accelerator, and reports the grab
//! state back as [`HotkeyStatus`] jobs. A press sends [`Job::Toggle`] to the worker (which talks
//! to the daemon), so the shortcut loop never waits on a socket. With no X11 display the Linux
//! thread logs and reports "no X11 display".
//!
//! The accelerator grammar matches the daemon's `parse_accelerator` in `src/pushnote/config.py`:
//! `+`-separated modifiers (Ctrl/Control, Alt, Shift, Meta/Super/Win; duplicates collapse) followed
//! by one key token (a single printable character, Space, Enter/Return, Tab, Esc/Escape,
//! Backspace, Delete, Insert, Home, End, PageUp, PageDown, Up, Down, Left, Right, F1–F24). At
//! least one modifier is required; an empty string disables the shortcut.

use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

#[cfg(unix)]
use std::time::Instant;

#[cfg(unix)]
use x11rb::connection::Connection;
#[cfg(unix)]
use x11rb::errors::ReplyError;
#[cfg(unix)]
use x11rb::protocol::xproto::{
    ConnectionExt, GrabMode, Keycode, Keysym, ModMask, Window,
};
#[cfg(unix)]
use x11rb::protocol::{ErrorKind, Event};
#[cfg(unix)]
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
#[cfg(unix)]
const LOCK_MASK: u8 = 1 << 1;
#[cfg(unix)]
const MOD2_MASK: u8 = 1 << 4;
#[cfg(unix)]
const LOCK_VARIANTS: [u8; 4] = [0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK];

/// How long after a release a matching press still counts as X11 auto-repeat (X sends
/// Release+Press pairs while a key is held).
#[cfg(any(unix, test))]
const REPEAT_HOLD_MS: u64 = 60;
/// How often the shortcut thread drains commands and key events.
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

}

#[cfg(unix)]
impl Accelerator {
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

// ---------------------------------------------------------------- Windows key mapping

// Win32 modifier flags for RegisterHotKey (the numeric values are stable across Windows versions,
// so the mapping is pure and unit-tested on every platform).
#[cfg(any(windows, test))]
pub const WIN_MOD_ALT: u32 = 0x0001;
#[cfg(any(windows, test))]
pub const WIN_MOD_CONTROL: u32 = 0x0002;
#[cfg(any(windows, test))]
pub const WIN_MOD_SHIFT: u32 = 0x0004;
#[cfg(any(windows, test))]
pub const WIN_MOD_WIN: u32 = 0x0008;
/// Holding a hotkey doesn't repeat WM_HOTKEY (Windows 7+).
#[cfg(windows)]
pub const WIN_MOD_NOREPEAT: u32 = 0x4000;

#[cfg(any(windows, test))]
/// The Win32 `MOD_*` mask for an accelerator's modifiers.
pub fn win_modifiers(mods: Mods) -> u32 {
    let mut mask = 0;
    if mods.ctrl {
        mask |= WIN_MOD_CONTROL;
    }
    if mods.alt {
        mask |= WIN_MOD_ALT;
    }
    if mods.shift {
        mask |= WIN_MOD_SHIFT;
    }
    if mods.meta {
        mask |= WIN_MOD_WIN;
    }
    mask
}

/// The virtual-key code for a canonical key token on the US layout: A–Z and 0–9 map to their
/// ASCII codes, named keys to their `VK_*` codes, and punctuation to the `VK_OEM_*` row.
/// Anything else (for example a shifted symbol or a non-US character) returns `None` and is
/// resolved with `VkKeyScanW` on Windows.
#[cfg(any(windows, test))]
pub fn vk_for_key(key: &str) -> Option<u32> {
    match key {
        "Space" => Some(0x20),
        "Enter" => Some(0x0D),
        "Tab" => Some(0x09),
        "Escape" => Some(0x1B),
        "Backspace" => Some(0x08),
        "Delete" => Some(0x2E),
        "Insert" => Some(0x2D),
        "Home" => Some(0x24),
        "End" => Some(0x23),
        "PageUp" => Some(0x21),
        "PageDown" => Some(0x22),
        "Up" => Some(0x26),
        "Down" => Some(0x28),
        "Left" => Some(0x25),
        "Right" => Some(0x27),
        other => {
            if let Some(number) = other
                .strip_prefix('F')
                .and_then(|rest| rest.parse::<u8>().ok())
                .filter(|number| (1..=24).contains(number))
            {
                return Some(0x70 + u32::from(number - 1));
            }
            let mut chars = other.chars();
            match (chars.next(), chars.next()) {
                (Some(c), None) if c.is_ascii_uppercase() || c.is_ascii_digit() => Some(c as u32),
                (Some(c), None) => vk_for_punctuation(c),
                _ => None,
            }
        }
    }
}

/// The US-layout `VK_OEM_*` code for a single punctuation character.
#[cfg(any(windows, test))]
fn vk_for_punctuation(c: char) -> Option<u32> {
    Some(match c {
        ';' => 0xBA,
        '=' => 0xBB,
        ',' => 0xBC,
        '-' => 0xBD,
        '.' => 0xBE,
        '/' => 0xBF,
        '`' => 0xC0,
        '[' => 0xDB,
        '\\' => 0xDC,
        ']' => 0xDD,
        '\'' => 0xDE,
        _ => return None,
    })
}

#[cfg(windows)]
impl Accelerator {
    /// The RegisterHotKey modifier mask and virtual-key code for this accelerator. Keys outside
    /// the US table are looked up with `VkKeyScanW`; any Shift/Ctrl/Alt state the layout needs to
    /// type that character is folded into the modifiers.
    pub fn win_binding(&self) -> Option<(u32, u32)> {
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::VkKeyScanW;

        let base = win_modifiers(self.mods);
        if let Some(vk) = vk_for_key(&self.key) {
            return Some((base, vk));
        }
        let mut chars = self.key.chars();
        match (chars.next(), chars.next()) {
            (Some(c), None) if (c as u32) <= 0xFFFF => {
                let scanned = unsafe { VkKeyScanW(c as u16) };
                if scanned == -1 {
                    return None;
                }
                let raw = scanned as u16;
                let vk = u32::from(raw & 0xFF);
                let state = (raw >> 8) & 0xFF;
                let mut mods = base;
                if state & 0x01 != 0 {
                    mods |= WIN_MOD_SHIFT;
                }
                if state & 0x02 != 0 {
                    mods |= WIN_MOD_CONTROL;
                }
                if state & 0x04 != 0 {
                    mods |= WIN_MOD_ALT;
                }
                Some((mods, vk))
            }
            _ => None,
        }
    }
}

/// Find the keycode for `target` in an X11 keyboard mapping (`keysyms_per_keycode` symbols per
/// keycode, starting at `first_keycode`). Columns 0 and 1 (unshifted and shifted) win over later
/// columns. Uppercase ASCII letters also match their lowercase keysym.
#[cfg(unix)]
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
#[cfg(any(unix, test))]
pub struct Debounce {
    pressed: bool,
    released_at: Option<u64>,
}

#[cfg(any(unix, test))]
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
    /// Ungrab and stop the listener.
    Stop,
}

/// The handle the worker (or the tray's quit path) uses to steer the shortcut listener thread.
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

    /// Ungrab and stop the listener thread. Safe to call more than once.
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
#[cfg(unix)]
const NO_DISPLAY: &str = "no X11 display";

#[cfg(unix)]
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

#[cfg(unix)]
struct Grabbed {
    accel: Accelerator,
    keycode: Keycode,
    base_mask: u8,
}

#[cfg(unix)]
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
#[cfg(unix)]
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

#[cfg(unix)]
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

#[cfg(unix)]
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

#[cfg(unix)]
fn ungrab(conn: &RustConnection, root: Window, grabbed: &Grabbed) {
    release_grab(conn, root, grabbed.base_mask, grabbed.keycode, &LOCK_VARIANTS);
    let _ = conn.flush();
}

#[cfg(unix)]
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

// ---------------------------------------------------------------- Windows listener

/// One press of a Windows hotkey sends one WM_HOTKEY message: MOD_NOREPEAT stops Windows from
/// auto-repeating while the chord is held, so each message is a fresh press (no release events
/// to debounce). This thread registers with a NULL window, which posts WM_HOTKEY to its own
/// message queue, and drains that queue with a short poll so worker commands are picked up.
#[cfg(windows)]
fn run(rx: Receiver<Command>, jobs: Sender<Job>) {
    win32::run(rx, jobs);
}

#[cfg(windows)]
mod win32 {
    use std::ptr;
    use std::thread;

    use windows_sys::Win32::Foundation::GetLastError;
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
        RegisterHotKey, UnregisterHotKey,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        ASFW_ANY, AllowSetForegroundWindow, MSG, PM_REMOVE, PeekMessageW, WM_HOTKEY,
    };

    use super::{
        Accelerator, Command, HotkeyStatus, Job, POLL_EVERY, Receiver, Sender, TryRecvError,
        WIN_MOD_NOREPEAT, parse, send_status,
    };

    /// RegisterHotKey's id for our one shortcut. NULL hwnd scopes it to this thread's queue.
    const HOTKEY_ID: i32 = 1;
    /// `ERROR_HOTKEY_ALREADY_REGISTERED`: another app owns the combination.
    const ERROR_HOTKEY_ALREADY_REGISTERED: u32 = 1409;

    pub(super) fn run(rx: Receiver<Command>, jobs: Sender<Job>) {
        let mut msg = MSG::default();
        // Touch the queue first so RegisterHotKey always has a thread message queue to post to.
        unsafe {
            PeekMessageW(&mut msg, ptr::null_mut(), 0, 0, 0);
        }

        let mut active: Option<Accelerator> = None;
        loop {
            loop {
                match rx.try_recv() {
                    Ok(Command::Set(accelerator)) => {
                        if active.take().is_some() {
                            unregister();
                        }
                        let status = match install(&accelerator) {
                            Ok(Some(accel)) => {
                                let status = HotkeyStatus::Active(accel.display());
                                active = Some(accel);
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
                        if active.take().is_some() {
                            unregister();
                        }
                        return;
                    }
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        if active.take().is_some() {
                            unregister();
                        }
                        return;
                    }
                }
            }

            // Drain this thread's message queue; WM_HOTKEY is the only one we care about.
            loop {
                let found = unsafe { PeekMessageW(&mut msg, ptr::null_mut(), 0, 0, PM_REMOVE) };
                if found == 0 {
                    break;
                }
                if msg.message == WM_HOTKEY && active.is_some() {
                    // Windows grants foreground activation permission to the process whose
                    // WM_HOTKEY handler runs (this thread). The preview overlay is spawned by
                    // the background Python daemon, which has no such permission, so Rune's
                    // OnDemand `SetForegroundWindow` would be refused and the card would appear
                    // without keyboard focus. Hand the permission to any process now so the
                    // overlay the daemon is about to spawn can take the foreground via Rune's
                    // `request_keys`. The grant is revoked by the next user input, so
                    // re-granting on every press covers both starting and manually stopping a
                    // recording; the common auto-stop case works as long as the user doesn't
                    // type or click elsewhere between the hotkey press and the overlay showing.
                    if unsafe { AllowSetForegroundWindow(ASFW_ANY) } == 0 {
                        let code = unsafe { GetLastError() };
                        eprintln!(
                            "pushnote-tray: AllowSetForegroundWindow failed (error {code})"
                        );
                    }
                    let _ = jobs.send(Job::Toggle);
                }
            }
            thread::sleep(POLL_EVERY);
        }
    }

    /// Register `accelerator` (empty string: nothing). Returns `Ok(None)` when disabled.
    fn install(accelerator: &str) -> Result<Option<Accelerator>, String> {
        let accelerator = accelerator.trim();
        if accelerator.is_empty() {
            return Ok(None);
        }
        let accel =
            parse(accelerator).ok_or_else(|| format!("invalid shortcut \"{accelerator}\""))?;
        let (modifiers, vk) = accel
            .win_binding()
            .ok_or_else(|| format!("no key for {} on this keyboard", accel.display()))?;
        let ok = unsafe {
            RegisterHotKey(ptr::null_mut(), HOTKEY_ID, modifiers | WIN_MOD_NOREPEAT, vk)
        };
        if ok == 0 {
            let code = unsafe { GetLastError() };
            let reason = if code == ERROR_HOTKEY_ALREADY_REGISTERED {
                format!("{} is already taken by another app", accel.display())
            } else {
                format!("Windows refused {} (error {code})", accel.display())
            };
            return Err(reason);
        }
        Ok(Some(accel))
    }

    fn unregister() {
        unsafe {
            UnregisterHotKey(ptr::null_mut(), HOTKEY_ID);
        }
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

    #[cfg(unix)]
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

    #[cfg(unix)]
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

    #[test]
    fn maps_virtual_keys_and_win_modifier_flags() {
        assert_eq!(vk_for_key("N"), Some(0x4E));
        assert_eq!(vk_for_key("0"), Some(0x30));
        assert_eq!(vk_for_key("9"), Some(0x39));
        assert_eq!(vk_for_key("/"), Some(0xBF));
        assert_eq!(vk_for_key(";"), Some(0xBA));
        assert_eq!(vk_for_key("`"), Some(0xC0));
        assert_eq!(vk_for_key("Space"), Some(0x20));
        assert_eq!(vk_for_key("Enter"), Some(0x0D));
        assert_eq!(vk_for_key("Tab"), Some(0x09));
        assert_eq!(vk_for_key("Escape"), Some(0x1B));
        assert_eq!(vk_for_key("Backspace"), Some(0x08));
        assert_eq!(vk_for_key("Delete"), Some(0x2E));
        assert_eq!(vk_for_key("Insert"), Some(0x2D));
        assert_eq!(vk_for_key("Home"), Some(0x24));
        assert_eq!(vk_for_key("End"), Some(0x23));
        assert_eq!(vk_for_key("PageUp"), Some(0x21));
        assert_eq!(vk_for_key("PageDown"), Some(0x22));
        assert_eq!(vk_for_key("Left"), Some(0x25));
        assert_eq!(vk_for_key("Right"), Some(0x27));
        assert_eq!(vk_for_key("Up"), Some(0x26));
        assert_eq!(vk_for_key("Down"), Some(0x28));
        assert_eq!(vk_for_key("F1"), Some(0x70));
        assert_eq!(vk_for_key("F12"), Some(0x7B));
        assert_eq!(vk_for_key("F24"), Some(0x87));
        assert_eq!(vk_for_key("É"), None, "non-ASCII keys resolve via VkKeyScanW");
        assert_eq!(vk_for_key("Nope"), None);

        // Ctrl → MOD_CONTROL, Alt → MOD_ALT, Shift → MOD_SHIFT, Meta → MOD_WIN.
        assert_eq!(
            win_modifiers(parse("Ctrl+Alt+N").unwrap().mods),
            WIN_MOD_CONTROL | WIN_MOD_ALT
        );
        assert_eq!(win_modifiers(parse("Shift+F9").unwrap().mods), WIN_MOD_SHIFT);
        assert_eq!(
            win_modifiers(parse("Meta+Alt+N").unwrap().mods),
            WIN_MOD_WIN | WIN_MOD_ALT
        );
        assert_eq!(
            win_modifiers(parse("Ctrl+Alt+Shift+Meta+K").unwrap().mods),
            WIN_MOD_CONTROL | WIN_MOD_ALT | WIN_MOD_SHIFT | WIN_MOD_WIN
        );

        // The default accelerator resolves to a full binding: Win+Alt+N.
        let default = parse(DEFAULT_ACCELERATOR).expect("default parses");
        assert_eq!(win_modifiers(default.mods), WIN_MOD_WIN | WIN_MOD_ALT);
        assert_eq!(vk_for_key(&default.key), Some(0x4E));
    }

    #[cfg(windows)]
    #[test]
    fn win32_constants_match_windows_sys() {
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
            MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, MOD_WIN, VK_0, VK_A, VK_BACK, VK_DELETE,
            VK_DOWN, VK_END, VK_ESCAPE, VK_F1, VK_F24, VK_HOME, VK_INSERT, VK_LEFT, VK_NEXT,
            VK_OEM_1, VK_OEM_2, VK_OEM_3, VK_OEM_4, VK_OEM_5, VK_OEM_6, VK_OEM_7, VK_OEM_COMMA,
            VK_OEM_MINUS, VK_OEM_PERIOD, VK_OEM_PLUS, VK_PRIOR, VK_RETURN, VK_RIGHT, VK_SPACE,
            VK_TAB, VK_UP,
        };

        assert_eq!(WIN_MOD_ALT, MOD_ALT);
        assert_eq!(WIN_MOD_CONTROL, MOD_CONTROL);
        assert_eq!(WIN_MOD_SHIFT, MOD_SHIFT);
        assert_eq!(WIN_MOD_WIN, MOD_WIN);
        assert_eq!(WIN_MOD_NOREPEAT, MOD_NOREPEAT);

        let pairs = [
            ("Space", u32::from(VK_SPACE)),
            ("Enter", u32::from(VK_RETURN)),
            ("Tab", u32::from(VK_TAB)),
            ("Escape", u32::from(VK_ESCAPE)),
            ("Backspace", u32::from(VK_BACK)),
            ("Delete", u32::from(VK_DELETE)),
            ("Insert", u32::from(VK_INSERT)),
            ("Home", u32::from(VK_HOME)),
            ("End", u32::from(VK_END)),
            ("PageUp", u32::from(VK_PRIOR)),
            ("PageDown", u32::from(VK_NEXT)),
            ("Up", u32::from(VK_UP)),
            ("Down", u32::from(VK_DOWN)),
            ("Left", u32::from(VK_LEFT)),
            ("Right", u32::from(VK_RIGHT)),
            ("F1", u32::from(VK_F1)),
            ("F24", u32::from(VK_F24)),
            ("A", u32::from(VK_A)),
            ("0", u32::from(VK_0)),
            (";", u32::from(VK_OEM_1)),
            ("=", u32::from(VK_OEM_PLUS)),
            (",", u32::from(VK_OEM_COMMA)),
            ("-", u32::from(VK_OEM_MINUS)),
            (".", u32::from(VK_OEM_PERIOD)),
            ("/", u32::from(VK_OEM_2)),
            ("`", u32::from(VK_OEM_3)),
            ("[", u32::from(VK_OEM_4)),
            ("\\", u32::from(VK_OEM_5)),
            ("]", u32::from(VK_OEM_6)),
            ("'", u32::from(VK_OEM_7)),
        ];
        for (key, expected) in pairs {
            assert_eq!(vk_for_key(key), Some(expected), "VK for {key}");
        }
    }

    #[cfg(windows)]
    #[test]
    fn resolves_layout_keys_with_vkkeyscan() {
        // Shifted punctuation isn't in the US table; VkKeyScanW finds the key and its state.
        let bang = parse("Ctrl+!").expect("ctrl+bang parses");
        let (mods, vk) = bang.win_binding().expect("VkKeyScanW resolves !");
        assert_eq!(vk & 0xFF, 0x31, "the 1 key on the US layout");
        assert_ne!(mods & WIN_MOD_CONTROL, 0);
        assert_ne!(mods & WIN_MOD_SHIFT, 0, "typing ! needs Shift on the US layout");

        // A plain letter in the table needs no layout lookup and adds nothing.
        let n = parse("Ctrl+Alt+N").expect("ctrl+alt+n parses");
        assert_eq!(n.win_binding(), Some((WIN_MOD_CONTROL | WIN_MOD_ALT, 0x4E)));
    }
}
