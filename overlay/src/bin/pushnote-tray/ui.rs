//! The settings window's frame: header with the daemon status, sidebar, scrolling pane and the
//! footer with the save state and actions — plus the loading / can't-reach-daemon pages shown
//! before a config is loaded.

use rune::{
    col, el, row, spacer, text, Align, Color, Cursor, Cx, El, Key, KeyEvent, ScrollSpec, Tx,
};

use crate::hotkey;
use crate::model::DaemonStatus;
use crate::panes;
use crate::state::{Pane, SaveState};
use crate::theme as t;
use crate::widgets::{ghost_button, primary_button, tally};
use crate::State;

pub fn view(s: &State, _cx: &mut Cx<State>) -> El {
    let mut window = col()
        .key("window")
        .w_full()
        .h_full()
        .fill(t::window_bg())
        .on_key_preview(on_key)
        .child(header(s))
        .child(rule("header-rule"))
        .child(body(s))
        .child(rule("footer-rule"))
        .child(footer(s));
    if s.add_open {
        window = window.child(panes::chooser_layer(s));
    }
    window
}

/// While the Hotkey pane is recording a shortcut every key goes to the capture (Esc cancels the
/// capture, not the window). Otherwise Esc closes the app chooser first, then the window (not
/// the app); Ctrl+S saves, Ctrl+W closes.
fn on_key(s: &mut State, ev: &KeyEvent, tx: &mut Tx) -> bool {
    if s.hotkey_capture.active {
        if ev.key == Key::Escape {
            s.cancel_hotkey_capture();
            return true;
        }
        if tx.key_repeat() {
            return true;
        }
        if let Some((mods, key)) = hotkey_chord(ev) {
            s.record_hotkey(mods, &key);
        }
        return true;
    }
    match ev.key {
        Key::Escape => {
            if s.add_open {
                s.close_add();
            } else {
                tx.close_window();
            }
            true
        }
        Key::Command('s') if ev.mods.cmd => {
            s.request_save();
            true
        }
        Key::Command('w') if ev.mods.cmd => {
            tx.close_window();
            true
        }
        _ => false,
    }
}

/// The chord a Rune key event stands for: Ctrl (or the platform's primary shortcut modifier), Alt,
/// Shift and Meta/Super, plus the canonical key token. Modifier-only presses and keys the
/// accelerator grammar can't name return `None`.
fn hotkey_chord(ev: &KeyEvent) -> Option<(hotkey::Mods, String)> {
    let mods = hotkey::Mods {
        ctrl: ev.mods.ctrl || ev.mods.cmd,
        alt: ev.mods.alt,
        shift: ev.mods.shift,
        meta: ev.mods.logo,
    };
    let key = chord_key(&ev.key)?;
    Some((mods, key))
}

fn chord_key(key: &Key) -> Option<String> {
    match key {
        Key::Text(text) => chord_char(text),
        // With Ctrl held a letter may arrive as the command char rather than text.
        Key::Command(c) => chord_char(&c.to_string()),
        Key::Enter => Some("Enter".into()),
        Key::Tab => Some("Tab".into()),
        Key::Backspace => Some("Backspace".into()),
        Key::Delete => Some("Delete".into()),
        Key::Insert => Some("Insert".into()),
        Key::Home => Some("Home".into()),
        Key::End => Some("End".into()),
        Key::PageUp => Some("PageUp".into()),
        Key::PageDown => Some("PageDown".into()),
        Key::Up => Some("Up".into()),
        Key::Down => Some("Down".into()),
        Key::Left => Some("Left".into()),
        Key::Right => Some("Right".into()),
        Key::Function(number) if (1..=24).contains(number) => Some(format!("F{number}")),
        _ => None,
    }
}

/// One typed character as a key token: Space for a space, the uppercase letter, or the symbol.
fn chord_char(text: &str) -> Option<String> {
    let mut chars = text.chars();
    let c = chars.next()?;
    if chars.next().is_some() || c.is_control() {
        return None;
    }
    if c == ' ' {
        return Some("Space".into());
    }
    if c.is_whitespace() {
        return None;
    }
    Some(c.to_uppercase().collect())
}

fn rule(key: &'static str) -> El {
    el().key(key)
        .w_full()
        .h(1.0)
        .fill(t::separator())
        .a11y_hidden()
}

fn header(s: &State) -> El {
    row()
        .key("header")
        .w_full()
        .h(60.0)
        .px(22.0)
        .items_center()
        .gap(11.0)
        .child(tally())
        .child(
            col()
                .key("title")
                .gap(1.0)
                .child(text("Pushnote").font(t::WINDOW_TITLE).color(t::ink()))
                .child(text("SETTINGS").font(t::EYEBROW).color(t::ink_muted())),
        )
        .child(spacer())
        .child(status_pill(&s.daemon))
}

fn status_pill(status: &DaemonStatus) -> El {
    let dot = if !status.reachable {
        t::error()
    } else if status.recording() {
        t::amber()
    } else {
        t::amber().alpha(0.55)
    };
    let ink = if !status.reachable {
        t::error()
    } else {
        t::ink_soft()
    };
    row()
        .key("daemon-status")
        .h(28.0)
        .px(11.0)
        .radius(14.0)
        .items_center()
        .gap(7.0)
        .fill(t::pill())
        .border(1.0, t::pill_edge())
        .label(status.header_text())
        .child(el().key("dot").size(7.0, 7.0).radius(3.5).fill(dot))
        .child(text(status.header_text()).font(t::STATUS).color(ink))
}

fn body(s: &State) -> El {
    if s.loaded.is_none() {
        return state_page(s);
    }
    row()
        .key("body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .child(sidebar(s))
        .child(
            el().key("side-rule")
                .w(1.0)
                .h_full()
                .fill(t::separator())
                .a11y_hidden(),
        )
        .child(main(s))
}

fn sidebar(s: &State) -> El {
    let mut bar = col()
        .key("sidebar")
        .w(198.0)
        .h_full()
        .pt(14.0)
        .px(12.0)
        .pb(14.0)
        .gap(3.0);
    for pane in Pane::ALL {
        bar = bar.child(nav_item(pane, pane == s.pane));
    }
    bar.child(spacer()).child(sidebar_foot(s))
}

fn nav_item(pane: Pane, selected: bool) -> El {
    el().key(pane.key())
        .role("tab")
        .label(pane.title())
        .checked(selected)
        .h(34.0)
        .px(10.0)
        .radius(8.0)
        .items_center()
        .gap(9.0)
        .cursor(Cursor::Pointer)
        .fill(if selected {
            t::chosen_fill()
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(if selected {
            t::chosen_fill_hover()
        } else {
            t::wash_hover()
        })
        .focusable(true)
        .press_on_return()
        .focus_ring(2.0, 1.0, t::amber().alpha(0.5))
        .focus_ring_radius(10.0)
        .on_press(move |s: &mut State, _tx: &mut Tx| s.show_pane(pane))
        .child(
            el().key("dot")
                .size(5.0, 5.0)
                .radius(2.5)
                .fill(if selected {
                    t::amber()
                } else {
                    Color::TRANSPARENT
                }),
        )
        .child(text(pane.title()).font(t::NAV).color(if selected {
            t::ink()
        } else {
            t::ink_soft()
        }))
}

fn sidebar_foot(s: &State) -> El {
    let version = if s.meta.version.is_empty() {
        "Pushnote".to_owned()
    } else {
        format!("Pushnote {}", s.meta.version)
    };
    let mut foot = col()
        .key("side-foot")
        .w_full()
        .gap(4.0)
        .px(8.0)
        .child(text(version).font(t::FOOT_MONO).color(t::ink_muted()));
    if !s.meta.config_path.is_empty() {
        foot = foot.child(
            text(display_path(&s.meta.config_path))
                .font(t::FOOT_MONO)
                .color(t::ink_faint())
                .w_full()
                .truncate_middle(),
        );
    }
    foot.child(
        text("Ctrl+S saves · Esc closes".to_owned())
            .font(t::DESC)
            .color(t::ink_faint()),
    )
}

/// The user's home folder: `$HOME` on Linux/macOS, `$USERPROFILE` on Windows.
pub fn home_dir() -> String {
    for name in ["HOME", "USERPROFILE"] {
        if let Ok(home) = std::env::var(name)
            && !home.is_empty()
        {
            return home;
        }
    }
    String::new()
}

fn display_path(path: &str) -> String {
    let home = home_dir();
    if home.is_empty() {
        return path.to_owned();
    }
    match path.strip_prefix(&home) {
        Some(rest) => format!("~{rest}"),
        None => path.to_owned(),
    }
}

fn main(s: &State) -> El {
    let mut content = col()
        .key(s.pane.key())
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .px(26.0)
        .pt(20.0)
        .pb(28.0)
        .gap(16.0)
        .child(pane_heading(s.pane));
    if let Some(error) = &s.load_error {
        content = content.child(banner(error));
    }
    content.child(panes::pane(s))
}

fn pane_heading(pane: Pane) -> El {
    col()
        .key("pane-heading")
        .w_full()
        .gap(4.0)
        .child(text(pane.title()).font(t::PANE_TITLE).color(t::ink()))
        .child(
            text(pane.blurb())
                .font(t::DESC)
                .color(t::ink_muted())
                .wrap(),
        )
}

fn banner(error: &str) -> El {
    row()
        .key("load-banner")
        .w_full()
        .px(14.0)
        .py(10.0)
        .radius(10.0)
        .items_center()
        .gap(12.0)
        .fill(t::error_fill())
        .border(1.0, t::error_edge())
        .child(
            text(format!("Couldn't reload: {error}"))
                .font(t::DESC)
                .color(t::error())
                .grow(1.0)
                .min_w(0.0)
                .wrap(),
        )
        .child(ghost_button("banner-retry", "Try again", |s, _tx| {
            s.request_reload()
        }))
}

fn state_page(s: &State) -> El {
    let (title, message, dot, show_retry) = if s.loading {
        (
            "Loading settings…".to_owned(),
            "Asking the pushnote daemon for its configuration.".to_owned(),
            t::amber(),
            false,
        )
    } else {
        (
            "Can't load settings".to_owned(),
            format!(
                "{}\nStart the pushnote daemon, then try again.",
                s.load_error
                    .clone()
                    .unwrap_or_else(|| "The pushnote daemon didn't answer.".into())
            ),
            t::error(),
            true,
        )
    };
    let mut card = col()
        .key("state-card")
        .w(480.0)
        .gap(10.0)
        .items_center()
        .px(30.0)
        .py(28.0)
        .radius(16.0)
        .fill(t::card())
        .border(1.0, t::card_edge())
        .child(
            el().key("state-dot")
                .size(15.0, 15.0)
                .radius(7.5)
                .center()
                .fill(dot.alpha(0.16))
                .child(
                    el().key("state-dot-core")
                        .size(7.0, 7.0)
                        .radius(3.5)
                        .fill(dot),
                ),
        )
        .child(text(title).font(t::WINDOW_TITLE).color(t::ink()))
        .child(
            text(message)
                .font(t::DESC)
                .color(t::ink_muted())
                .w_full()
                .align(Align::Center)
                .wrap(),
        );
    if show_retry {
        card = card
            .child(el().h(4.0))
            .child(ghost_button("state-retry", "Try again", |s, _tx| {
                s.request_reload()
            }));
    }
    el().key("state").w_full().grow(1.0).center().child(card)
}

fn footer(s: &State) -> El {
    let (message, color) = footer_status(s);
    let can_save =
        s.loaded.is_some() && s.is_dirty() && !s.loading && !matches!(s.save, SaveState::Saving);
    row()
        .key("footer")
        .w_full()
        .h(60.0)
        .px(22.0)
        .items_center()
        .gap(10.0)
        .child(
            row()
                .key("footer-status")
                .grow(1.0)
                .min_w(0.0)
                .items_center()
                .child(text(message).font(t::DESC).color(color).wrap()),
        )
        .child(ghost_button("reload", "Reload", |s, _tx| {
            s.request_reload()
        }))
        .child(ghost_button("close", "Close", |_s, tx| tx.close_window()))
        .child(primary_button("save", "Save", can_save, |s, _tx| {
            s.request_save()
        }))
}

fn footer_status(s: &State) -> (String, Color) {
    if !s.field_errors.is_empty() {
        let count = s.field_errors.len();
        let message = if count == 1 {
            "One field needs a fix before saving.".to_owned()
        } else {
            format!("{count} fields need a fix before saving.")
        };
        (message, t::error())
    } else if matches!(s.save, SaveState::Saving) {
        ("Saving…".to_owned(), t::ink_muted())
    } else if let SaveState::Failed(message) = &s.save {
        (message.clone(), t::error())
    } else if s.is_dirty() {
        ("Unsaved changes".to_owned(), t::ink_muted())
    } else if matches!(s.save, SaveState::Saved) {
        ("Saved".to_owned(), t::amber())
    } else if s.loaded.is_none() && s.loading {
        ("Loading settings…".to_owned(), t::ink_muted())
    } else {
        (String::new(), t::ink_muted())
    }
}
