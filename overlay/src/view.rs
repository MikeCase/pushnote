//! The preview card: one column — header (tally light, eyebrow, destination), the editable
//! transcript, context chips, then a footer with key hints and the two buttons.
//!
//! The overlay window is a little larger than the card so the card's shadow has room to fall
//! inside the window; the margin around the card is transparent and takes no pointer input.

use rune::{
    auto_grow, col, el, icon, row, spacer, text, text_input, Color, Cursor, Cx, El, Icon,
    SelectionStyle, Transition, Tx,
};

use crate::theme as t;
use crate::{Action, State};

/// Card size (points) and the transparent room around it inside the overlay window:
/// `(side, top, bottom)`.
pub const CARD_SIZE: (f32, f32) = (640.0, 264.0);
pub const SHADOW_PAD: (f32, f32, f32) = (26.0, 18.0, 40.0);

/// Room for two rows of context chips; anything beyond is clipped.
const CHIPS_MAX_H: f32 = 24.0 * 2.0 + 6.0;
/// Longest a chip's key and value can grow before they elide, so one chip can't swallow a row.
const CHIP_KEY_MAX_W: f32 = 96.0;
const CHIP_VALUE_MAX_W: f32 = 128.0;
/// Longest the destination label grows before it elides.
const DEST_LABEL_MAX_W: f32 = 190.0;
/// Space between shortcut hints in the footer.
const HINT_GAP: f32 = 14.0;

/// A small down chevron after the destination label: "this cycles".
const CHEVRON: Icon = Icon {
    name: "chevron-down",
    view: 16.0,
    body: r#"<path d="M 4 6.25 L 8 10.25 L 12 6.25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub fn window_size() -> (f32, f32) {
    (
        CARD_SIZE.0 + SHADOW_PAD.0 * 2.0,
        CARD_SIZE.1 + SHADOW_PAD.1 + SHADOW_PAD.2,
    )
}

pub fn view(s: &State, _cx: &mut Cx<State>) -> El {
    col()
        .key("stage")
        .w_full()
        .h_full()
        .pt(SHADOW_PAD.1)
        .px(SHADOW_PAD.0)
        .pb(SHADOW_PAD.2)
        .child(card(s))
}

fn card(s: &State) -> El {
    let mut card = col()
        .key("card")
        .w_full()
        .h_full()
        .radius(18.0)
        .fill(t::card())
        .border(1.0, t::card_edge())
        .shadow(14.0, 32.0, t::shadow())
        .shadow(2.0, 6.0, t::contact())
        .pt(18.0)
        .px(24.0)
        .pb(16.0)
        .transition(Transition::offset(0.0, -12.0).combined(Transition::opacity()))
        .hit()
        .preserve_focus_on_press(true)
        // Claiming the press makes the card itself the press target, so a click on the card's
        // blank or non-interactive parts keeps the transcript focused (dropping this handler
        // leaves `preserve_focus_on_press` ineffective for those clicks) and counts as activity.
        .on_press(|s: &mut State, _tx: &mut Tx| s.touch())
        .on_key_preview(crate::card_key)
        .child(header(s))
        .child(el().h(12.0))
        .child(transcript(s))
        .child(spacer());

    let chips: Vec<&str> = s
        .chips
        .iter()
        .map(|chip| chip.trim())
        .filter(|chip| !chip.is_empty())
        .collect();
    if !chips.is_empty() {
        let mut strip = row()
            .key("chips")
            .w_full()
            .gap(6.0)
            .flex_wrap()
            .items_center()
            .max_h(CHIPS_MAX_H)
            .clip_rounded(0.0);
        for (i, raw) in chips.iter().enumerate() {
            strip = strip.child(chip(i, raw));
        }
        card = card.child(strip).child(el().h(11.0));
    }

    card.child(el().key("rule").w_full().h(1.0).fill(t::separator()))
        .child(el().h(11.0))
        .child(footer(s))
}

/// A small lit dot: the "voice captured" tally.
fn tally() -> El {
    el().key("tally")
        .size(15.0, 15.0)
        .radius(7.5)
        .center()
        .fill(t::amber().alpha(0.16))
        .child(
            el().key("tally-dot")
                .size(7.0, 7.0)
                .radius(3.5)
                .fill(t::amber()),
        )
}

fn header(s: &State) -> El {
    let mut head = row()
        .key("header")
        .w_full()
        .h(24.0)
        .items_center()
        .gap(8.0)
        .child(tally())
        .child(text("Voice note").font(t::EYEBROW).color(t::ink_muted()))
        .child(spacer());

    if let Some(label) = s.target.label() {
        head = head.child(if s.target.is_picker() {
            destination_pill(label)
        } else {
            static_destination(label)
        });
    }
    head
}

/// One destination, or a label from a payload that offered no choices: plain text.
fn static_destination(label: &str) -> El {
    row()
        .key("destination")
        .items_center()
        .gap(5.0)
        .child(text("→").font(t::ARROW).color(t::amber()))
        .child(
            text(label.to_owned())
                .font(t::DESTINATION)
                .color(t::ink_soft())
                .max_w(DEST_LABEL_MAX_W)
                .truncate(),
        )
}

/// Two or more destinations: the current one as a pill. A click (or Ctrl+D) selects the next.
fn destination_pill(label: &str) -> El {
    el().key("destination")
        .role("button")
        .label(format!("Destination: {label}. Activate to change."))
        .hit()
        .h(24.0)
        .px(9.0)
        .radius(12.0)
        .items_center()
        .gap(5.0)
        .fill(t::pill())
        .border(1.0, t::pill_edge())
        .hover_fill(t::picker_fill_hover())
        .hover_border(t::picker_edge_hover())
        .press_fill(t::picker_fill_press())
        .cursor(Cursor::Pointer)
        .press_scale(0.97)
        .on_press(|s: &mut State, _tx: &mut Tx| {
            s.cycle_destination();
        })
        .child(text("→").font(t::ARROW).color(t::amber()))
        .child(
            text(label.to_owned())
                .font(t::DESTINATION)
                .color(t::ink())
                .max_w(DEST_LABEL_MAX_W)
                .truncate(),
        )
        .child(icon(&CHEVRON, 10.0).key("chevron").color(t::ink_muted()))
}

fn transcript(s: &State) -> El {
    let field = text_input(&s.note, t::TRANSCRIPT)
        .key("note")
        .label("Voice note transcript")
        .w_full()
        .hit()
        .color(t::ink())
        .caret_color(t::amber())
        .selection_style(SelectionStyle::new(t::selection()))
        .placeholder("Type a note…", t::ink_faint())
        .on_edit(|s: &mut State| &mut s.note)
        .on_input_change(|s: &mut State, _tx: &mut Tx| s.touch())
        .on_submit(|s: &mut State, tx: &mut Tx| crate::finish(s, tx, Action::Save));
    // Three lines tall; a longer transcript scrolls inside with the caret kept in view.
    auto_grow(field, 3, 3)
}

/// Split a chip into its key and value. `repo \`pushnote\`` and `repo pushnote` both give
/// `("repo", "pushnote")`; anything else is shown whole.
pub(crate) fn split_chip(raw: &str) -> (Option<&str>, &str) {
    let raw = raw.trim();
    if let Some(open) = raw.find('`') {
        if let Some(close) = raw[open + 1..].find('`') {
            let key = raw[..open].trim();
            let value = &raw[open + 1..open + 1 + close];
            return (Some(key).filter(|k| !k.is_empty()), value);
        }
    }
    match raw.split_once(char::is_whitespace) {
        Some((key, rest)) if !rest.trim().is_empty() => (Some(key), rest.trim()),
        _ => (None, raw),
    }
}

fn chip(i: usize, raw: &str) -> El {
    let (key, value) = split_chip(raw);
    let mut pill = row()
        .key(format!("chip-{i}"))
        .h(24.0)
        .px(9.0)
        .radius(7.0)
        .items_center()
        .gap(6.0)
        .fill(t::pill())
        .border(1.0, t::pill_edge());
    if let Some(key) = key {
        pill = pill.child(
            text(key.to_uppercase())
                .font(t::CHIP_KEY)
                .color(t::ink_muted())
                .max_w(CHIP_KEY_MAX_W)
                .truncate(),
        );
    }
    if !value.is_empty() {
        pill = pill.child(
            text(value.to_owned())
                .font(t::CHIP_VALUE)
                .color(t::ink_soft())
                .max_w(CHIP_VALUE_MAX_W)
                .truncate(),
        );
    }
    pill
}

fn keycap(label: &'static str) -> El {
    el().h(19.0)
        .px(5.5)
        .radius(5.0)
        .items_center()
        .fill(t::key_fill())
        .border(1.0, t::key_edge())
        .child(text(label).font(t::KEYCAP).color(t::ink_soft()))
}

fn hint(keys: &[&'static str], label: &'static str) -> El {
    let mut group = row().items_center().gap(4.0);
    for key in keys {
        group = group.child(keycap(key));
    }
    group.child(text(label).font(t::HINT).color(t::ink_muted()).ml(3.0))
}

fn footer(s: &State) -> El {
    let mut hints = row()
        .key("hints")
        .items_center()
        .gap(HINT_GAP)
        .child(hint(&["Enter"], "save"))
        .child(hint(&["Esc"], "discard"))
        .child(hint(&["Ctrl", "R"], "re-record"));
    if s.target.is_picker() {
        hints = hints.child(hint(&["Ctrl", "D"], "destination"));
    }

    row()
        .key("footer")
        .w_full()
        .h(34.0)
        .items_center()
        .child(hints)
        .child(spacer())
        .child(ghost_button("discard", "Discard", Action::Discard))
        .child(el().w(8.0))
        .child(primary_button("save", "Save", Action::Save))
}

fn ghost_button(key: &'static str, label: &'static str, action: Action) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .hit()
        .h(34.0)
        .px(14.0)
        .radius(10.0)
        .center()
        .fill(Color::TRANSPARENT)
        .border(1.0, t::ghost_edge())
        .hover_fill(t::ghost_fill_hover())
        .hover_border(t::ghost_edge_hover())
        .press_fill(t::ghost_fill_press())
        .cursor(Cursor::Pointer)
        .press_scale(0.97)
        .on_press(move |s: &mut State, tx: &mut Tx| crate::finish(s, tx, action))
        .child(text(label).font(t::BUTTON).color(t::ink_soft()))
}

fn primary_button(key: &'static str, label: &'static str, action: Action) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .hit()
        .h(34.0)
        .px(18.0)
        .radius(10.0)
        .center()
        .fill(t::amber())
        .hover_fill(t::amber_hover())
        .press_fill(t::amber_press())
        .shadow(2.0, 10.0, t::amber().alpha(0.20))
        .cursor(Cursor::Pointer)
        .press_scale(0.97)
        .on_press(move |s: &mut State, tx: &mut Tx| crate::finish(s, tx, action))
        .child(text(label).font(t::BUTTON).color(t::amber_ink()))
}
