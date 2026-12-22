//! Building blocks for the settings window: cards, rows, switches, option pills, text fields and
//! buttons. Plain elements, so they share the preview card's palette, type and motion.

use std::rc::Rc;

use rune::tok::motion;
use rune::{Align, Color, Cursor, El, SelectionStyle, TextEdit, Tx, col, el, row, text, text_input};

use crate::theme as t;
use crate::State;

/// The lit dot used beside "Pushnote" in the header.
pub fn tally() -> El {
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

/// A rounded surface holding a stack of rows, with inset hairlines between them.
pub fn card(rows: Vec<El>) -> El {
    let mut body = col()
        .key("card")
        .w_full()
        .radius(14.0)
        .fill(t::card())
        .border(1.0, t::card_edge())
        .padding(6.0);
    for (i, child) in rows.into_iter().enumerate() {
        if i > 0 {
            body = body.child(
                el().key(format!("sep-{i}"))
                    .h(1.0)
                    .ml(12.0)
                    .mr(12.0)
                    .fill(t::separator())
                    .a11y_hidden(),
            );
        }
        body = body.child(child);
    }
    body
}

/// An uppercase heading over a card.
pub fn section(key: &'static str, title: &str, rows: Vec<El>) -> El {
    col()
        .key(key)
        .w_full()
        .gap(7.0)
        .child(
            text(title.to_uppercase())
                .font(t::SECTION)
                .color(t::ink_muted())
                .ml(12.0),
        )
        .child(card(rows))
}

/// A setting row: title (and optional description, and any validation message) on the left, the
/// control on the right. The error sits in the text column so the control keeps its place.
pub fn row_two(
    key: impl rune::IntoMemoKey,
    title: impl Into<String>,
    desc: Option<&str>,
    error: Option<&str>,
    control: El,
) -> El {
    let mut left = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(2.0)
        .child(text(title.into()).font(t::ROW).color(t::ink()));
    if let Some(desc) = desc {
        left = left.child(text(desc.to_owned()).font(t::DESC).color(t::ink_muted()).wrap());
    }
    if let Some(error) = error {
        left = left.child(
            el().pt(1.0).child(
                text(error.to_owned())
                    .font(t::ERROR)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }
    row().key(key)
        .w_full()
        .min_h(54.0)
        .px(12.0)
        .py(9.0)
        .items_center()
        .gap(18.0)
        .child(left)
        .child(control)
}

/// A block row: title, description, then content stacked underneath (lists of choices, etc.).
pub fn row_block(
    key: impl rune::IntoMemoKey,
    title: impl Into<String>,
    desc: Option<&str>,
    content: El,
) -> El {
    let mut body = col()
        .key(key)
        .w_full()
        .px(12.0)
        .py(11.0)
        .gap(3.0)
        .child(text(title.into()).font(t::ROW).color(t::ink()));
    if let Some(desc) = desc {
        body = body.child(
            text(desc.to_owned())
                .font(t::DESC)
                .color(t::ink_muted())
                .wrap(),
        );
    }
    body.child(el().h(6.0)).child(content)
}

/// Dim a whole row (fields of a disabled app stay visible but out of reach).
pub fn dim(element: El, dimmed: bool) -> El {
    if dimmed {
        element.opacity(0.45)
    } else {
        element
    }
}

/// A 38×22 switch in a 46×32 hit target. Disabled draws it dimmed and ignores presses.
pub fn switch(
    key: String,
    label: String,
    on: bool,
    disabled: bool,
    press: impl Fn(&mut State, &mut Tx) + 'static,
) -> El {
    let track = el()
        .key("track")
        .size(38.0, 22.0)
        .radius(11.0)
        .motion(motion::SNAPPY)
        .fill(if on { t::amber() } else { t::track_off() })
        .child(
            el().key("knob")
                .size(18.0, 18.0)
                .absolute(if on { 18.0 } else { 2.0 }, 2.0)
                .radius(9.0)
                .fill(t::knob())
                .shadow(1.0, 2.0, Color::BLACK.alpha(0.35)),
        )
        .a11y_hidden();
    let mut hit = el()
        .key(key)
        .size(46.0, 32.0)
        .radius(16.0)
        .center()
        .role("switch")
        .label(label)
        .checked(on);
    if disabled {
        hit = hit.disabled(true).opacity(0.45);
    } else {
        hit = hit
            .focusable(true)
            .press_on_return()
            .cursor(Cursor::Pointer)
            .hover_fill(t::wash_hover())
            .press_fill(t::wash_press())
            .focus_ring(2.0, 2.0, t::amber().alpha(0.5))
            .focus_ring_radius(18.0)
            .on_press(move |s: &mut State, tx: &mut Tx| press(s, tx));
    }
    hit.child(track)
}

/// One option of a single-choice group.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Choice {
    pub id: String,
    pub label: String,
}

impl Choice {
    pub fn new(id: impl Into<String>, label: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            label: label.into(),
        }
    }

    /// Choices from plain ids, labelled by `label`.
    pub fn from_ids(ids: &[String], label: impl Fn(&str) -> String) -> Vec<Choice> {
        ids.iter()
            .map(|id| Choice::new(id.clone(), label(id)))
            .collect()
    }
}

/// A wrapped row of single-choice pills; the selected one is tinted amber.
pub fn pills(
    key: impl rune::IntoMemoKey,
    choices: Vec<Choice>,
    selected: &str,
    disabled: bool,
    pick: impl Fn(&mut State, &str) + 'static,
) -> El {
    let pick = Rc::new(pick);
    let mut group = row()
        .key(key)
        .role("radiogroup")
        .flex_wrap()
        .gap(6.0)
        .items_center();
    for choice in choices {
        let on = choice.id == selected;
        let id = choice.id.clone();
        let pick = pick.clone();
        let mut pill = el()
            .key(format!("opt-{}", choice.id))
            .role("radio")
            .label(choice.label.clone())
            .checked(on)
            .h(28.0)
            .px(11.0)
            .radius(8.0)
            .center()
            .border(1.0, if on { t::chosen_edge() } else { t::pill_edge() })
            .fill(if on { t::chosen_fill() } else { t::pill() })
            .child(
                text(choice.label)
                    .font(t::CHOICE)
                    .color(if on { t::ink() } else { t::ink_soft() })
                    .a11y_hidden(),
            );
        if disabled {
            pill = pill.disabled(true).opacity(0.5);
        } else {
            pill = pill
                .focusable(true)
                .press_on_return()
                .cursor(Cursor::Pointer)
                .hover_fill(if on {
                    t::chosen_fill_hover()
                } else {
                    t::wash_hover()
                })
                .hover_border(if on {
                    t::chosen_edge()
                } else {
                    Color::WHITE.alpha(0.16)
                })
                .focus_ring(2.0, 1.0, t::amber().alpha(0.5))
                .focus_ring_radius(10.0)
                .on_press(move |s: &mut State, _tx: &mut Tx| pick(s, &id));
        }
        group = group.child(pill);
    }
    group
}

/// Height of every single-line text field in the settings window: the same as the footer's
/// buttons, so a row of fields and buttons lines up.
pub const FIELD_HEIGHT: f32 = 34.0;

/// How a text field looks and behaves.
pub struct FieldOpts {
    placeholder: &'static str,
    mono: bool,
    width: f32,
    disabled: bool,
    error: bool,
}

impl FieldOpts {
    pub fn new(width: f32) -> Self {
        Self {
            placeholder: "",
            mono: false,
            width,
            disabled: false,
            error: false,
        }
    }

    pub fn mono(mut self) -> Self {
        self.mono = true;
        self
    }

    pub fn placeholder(mut self, text: &'static str) -> Self {
        self.placeholder = text;
        self
    }

    pub fn disabled(mut self, disabled: bool) -> Self {
        self.disabled = disabled;
        self
    }

    pub fn error(mut self, error: bool) -> Self {
        self.error = error;
        self
    }
}

/// A single-line text field bound to one draft field.
pub fn text_field<F>(
    key: impl rune::IntoMemoKey,
    label: impl Into<String>,
    edit: &TextEdit,
    accessor: F,
    opts: FieldOpts,
) -> El
where
    F: for<'a> Fn(&'a mut State) -> &'a mut TextEdit + 'static,
{
    field_with(key, label, edit, opts, |field| field.on_edit(accessor))
}

/// Like [`text_field`], for a field that may leave the draft while it is still mounted (the
/// dynamic fields of a notes app); its events are dropped instead of panicking.
pub fn text_field_opt<F>(
    key: impl rune::IntoMemoKey,
    label: impl Into<String>,
    edit: &TextEdit,
    accessor: F,
    opts: FieldOpts,
) -> El
where
    F: for<'a> Fn(&'a mut State) -> Option<&'a mut TextEdit> + 'static,
{
    field_with(key, label, edit, opts, |field| field.on_edit_opt(accessor))
}

fn field_with(
    key: impl rune::IntoMemoKey,
    label: impl Into<String>,
    edit: &TextEdit,
    opts: FieldOpts,
    bind: impl FnOnce(El) -> El,
) -> El {
    let style = if opts.mono { t::INPUT_MONO } else { t::INPUT };
    let field = text_input(edit, style)
        .key(key)
        .label(label)
        .single_line()
        .h(FIELD_HEIGHT)
        .px(10.0)
        // The field is taller than its 17 pt line, so centre the line (and caret, selection,
        // placeholder and hit-testing with it) instead of letting it hug the top edge.
        .align_y(Align::Center)
        .radius(8.0)
        .w(opts.width)
        .fill(if opts.error { t::error_fill() } else { t::input_fill() })
        .border(1.0, if opts.error { t::error_edge() } else { t::input_edge() })
        .color(if opts.disabled { t::ink_muted() } else { t::ink() })
        .placeholder(opts.placeholder, t::ink_faint())
        .caret_color(t::amber())
        .selection_style(SelectionStyle::new(t::amber().alpha(0.33)))
        .focus_ring(2.0, 0.0, t::amber().alpha(0.55))
        .focus_ring_radius(10.0)
        .on_input_change(|s: &mut State, _tx: &mut Tx| s.edited());
    let field = bind(field);
    if opts.disabled { field.disabled(true) } else { field }
}

/// The amber primary button (Save). Disabled when there is nothing to save.
pub fn primary_button(
    key: &'static str,
    label: &'static str,
    enabled: bool,
    press: impl Fn(&mut State, &mut Tx) + 'static,
) -> El {
    let button = el()
        .key(key)
        .role("button")
        .label(label)
        .h(34.0)
        .px(18.0)
        .radius(10.0)
        .center()
        .fill(t::amber())
        .child(text(label).font(t::BUTTON).color(t::amber_ink()));
    if enabled {
        button
            .focusable(true)
            .press_on_return()
            .cursor(Cursor::Pointer)
            .hover_fill(t::amber_hover())
            .press_fill(t::amber_press())
            .press_scale(0.97)
            .focus_ring(2.0, 2.0, t::amber().alpha(0.5))
            .focus_ring_radius(12.0)
            .on_press(move |s: &mut State, tx: &mut Tx| press(s, tx))
    } else {
        button.disabled(true).opacity(0.32)
    }
}

/// A small quiet text button for card headers ("Make default", "Remove").
pub fn ghost_small_button(
    key: impl rune::IntoMemoKey,
    label: &'static str,
    press: impl Fn(&mut State, &mut Tx) + 'static,
) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .h(26.0)
        .px(10.0)
        .radius(8.0)
        .center()
        .fill(Color::TRANSPARENT)
        .border(1.0, t::ghost_edge())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .hover_fill(t::ghost_fill_hover())
        .hover_border(t::ghost_edge_hover())
        .press_fill(t::ghost_fill_press())
        .focus_ring(2.0, 2.0, t::amber().alpha(0.5))
        .focus_ring_radius(10.0)
        .on_press(move |s: &mut State, tx: &mut Tx| press(s, tx))
        .child(text(label).font(t::SMALL_BUTTON).color(t::ink_soft()))
}

/// An outlined quiet button (Close, Reload, Try again).
pub fn ghost_button(
    key: &'static str,
    label: &'static str,
    press: impl Fn(&mut State, &mut Tx) + 'static,
) -> El {
    el().key(key)
        .role("button")
        .label(label)
        .h(34.0)
        .px(14.0)
        .radius(10.0)
        .center()
        .fill(Color::TRANSPARENT)
        .border(1.0, t::ghost_edge())
        .focusable(true)
        .press_on_return()
        .cursor(Cursor::Pointer)
        .hover_fill(t::ghost_fill_hover())
        .hover_border(t::ghost_edge_hover())
        .press_fill(t::ghost_fill_press())
        .press_scale(0.97)
        .focus_ring(2.0, 2.0, t::amber().alpha(0.5))
        .focus_ring_radius(12.0)
        .on_press(move |s: &mut State, tx: &mut Tx| press(s, tx))
        .child(text(label).font(t::BUTTON).color(t::ink_soft()))
}
