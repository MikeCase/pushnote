//! The recording pill: an always-on-top, click-through overlay shown while the daemon records.
//! It never takes keyboard focus or pointer input — it only reports, like the preview card's
//! quieter sibling.

use rune::tok::TextStyle;
use rune::{col, el, row, text, Availability, Cx, El, OverlayHandle, Transition, Tx};

use crate::theme as t;
use crate::widgets::tally;

/// Pill size (points) and the transparent room around it inside the overlay window:
/// `(side, top, bottom)` — the same shadow padding as the preview card.
pub const PILL_SIZE: (f32, f32) = (332.0, 44.0);
pub const SHADOW_PAD: (f32, f32, f32) = (24.0, 16.0, 36.0);
/// Window inset from the top of the screen; the pill's own top lands at 48 pt, where the
/// preview card appears when recording stops.
pub const TOP_MARGIN: f32 = 32.0;

const RECORDING: TextStyle = TextStyle::new(13.5, 600.0);
const TIME: TextStyle = TextStyle::new(12.0, 500.0).mono();
const KEYCAP: TextStyle = TextStyle::new(10.0, 500.0).mono();
const HINT: TextStyle = TextStyle::new(11.5, 400.0);

/// Longest accelerator that still fits in the pill's keycap; longer ones show a short phrase.
const HOTKEY_MAX_CHARS: usize = 16;

pub struct Pill {
    pub seconds: u64,
    /// The configured toggle shortcut, shown in the "to stop" hint while recording.
    pub hotkey: String,
    pub handle: Option<OverlayHandle<Pill>>,
}

impl Default for Pill {
    fn default() -> Self {
        Self {
            seconds: 0,
            hotkey: crate::hotkey::DEFAULT_ACCELERATOR.to_owned(),
            handle: None,
        }
    }
}

pub fn window_size() -> (f32, f32) {
    (
        PILL_SIZE.0 + SHADOW_PAD.0 * 2.0,
        PILL_SIZE.1 + SHADOW_PAD.1 + SHADOW_PAD.2,
    )
}

pub fn view(p: &Pill, _cx: &mut Cx<Pill>) -> El {
    let clock = format!("{}:{:02}", p.seconds / 60, p.seconds % 60);
    let mut strip = row()
        .key("pill")
        .w_full()
        .h_full()
        .radius(22.0)
        .fill(t::card())
        .border(1.0, t::card_edge())
        .shadow(10.0, 26.0, t::shadow())
        .shadow(2.0, 5.0, t::contact())
        .px(16.0)
        .gap(9.0)
        .items_center()
        .justify_center()
        .transition(Transition::offset(0.0, -10.0).combined(Transition::opacity()))
        .child(tally())
        .child(text("Recording").font(RECORDING).color(t::ink()))
        .child(text(clock).font(TIME).color(t::amber()).w(32.0))
        .child(el().key("pill-rule").w(1.0).h(16.0).fill(t::separator()));
    let hotkey = p.hotkey.trim();
    if hotkey.is_empty() {
        // Shortcut disabled: nothing to press, just the word "to stop" stays out of this.
        strip = strip.child(text("to stop").font(HINT).color(t::ink_muted()));
    } else if hotkey.chars().count() <= HOTKEY_MAX_CHARS {
        strip = strip
            .child(keycap(hotkey.to_owned()))
            .child(text("to stop").font(HINT).color(t::ink_muted()));
    } else {
        // A long chord doesn't fit in the 332 pt pill: name the action instead of clipping it.
        strip = strip
            .child(text("press the shortcut").font(HINT).color(t::ink_muted()))
            .child(text("to stop").font(HINT).color(t::ink_muted()));
    }
    col()
        .key("stage")
        .w_full()
        .h_full()
        .pt(SHADOW_PAD.1)
        .px(SHADOW_PAD.0)
        .pb(SHADOW_PAD.2)
        .child(strip)
}

fn keycap(label: String) -> El {
    el().h(20.0)
        .px(6.0)
        .radius(5.0)
        .items_center()
        .fill(t::key_fill())
        .border(1.0, t::key_edge())
        .child(text(label).font(KEYCAP).color(t::ink_soft()))
}

/// Report a broken overlay once, to stderr; the tray keeps working without it.
pub fn on_availability(p: &mut Pill, availability: Availability, _tx: &mut Tx) {
    if matches!(availability, Availability::Unavailable) {
        match p.handle.as_ref().and_then(OverlayHandle::failure) {
            Some(reason) => eprintln!("pushnote-tray: recording overlay unavailable: {reason}"),
            None => eprintln!("pushnote-tray: recording overlay unavailable"),
        }
    }
}
