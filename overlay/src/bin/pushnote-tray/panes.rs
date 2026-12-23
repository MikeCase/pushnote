//! The settings panes: Notes apps, Hotkey, Audio, Speech to text, Preview & outbox and Updates.
//! Each is a column of cards built from `widgets` and driven by `State`'s draft and daemon
//! state.

use rune::{
    col, edit_access, edit_access_opt, el, row, spacer, text, Color, Cursor, El, ScrollSpec,
    TextEdit, Tx,
};

use crate::config_model::{
    dbfs_text, expand_home, parse_speech_threshold, speech_threshold_slider_value, Field,
    FieldControl, SinkField, SinkInstance, DEFAULT_KEEP_DIR, SPEECH_THRESHOLD_MAX,
    SPEECH_THRESHOLD_MIN, SPEECH_THRESHOLD_STEP,
};
use crate::hotkey;
use crate::model::{
    checked_at_text, version_label, DownloadState, FieldKind, FieldOption, HotkeyStatus,
    ModelStatus,
};
use crate::state::Pane;
use crate::theme as t;
use crate::widgets::{
    card, dim, ghost_button, ghost_small_button, pills, primary_button, quiet_button, row_block,
    row_two, row_with, section, slider, small_primary_button, spinner, switch, text_field,
    text_field_opt, Choice, FieldOpts, SliderSpec, FIELD_HEIGHT,
};
use crate::State;

/// Width of a free-text field in a notes-app card.
const TEXT_FIELD_W: f32 = 260.0;
/// Width of a number field in a notes-app card.
const NUMBER_FIELD_W: f32 = 92.0;
/// Width of a notes app's name field in its card header.
const NAME_FIELD_W: f32 = 180.0;

pub fn pane(s: &State) -> El {
    match s.pane {
        Pane::Apps => apps(s),
        Pane::Hotkey => hotkey_pane(s),
        Pane::Audio => audio(s),
        Pane::Stt => stt(s),
        Pane::Preview => preview(s),
        Pane::Updates => updates(s),
    }
}

fn pane_col(key: &'static str, sections: Vec<El>) -> El {
    col().key(key).w_full().gap(18.0).children(sections)
}

/// A text field row with its label, description, error message and dim state.
#[allow(clippy::too_many_arguments)]
fn field_row(
    s: &State,
    row_key: &'static str,
    title: &'static str,
    desc: Option<&'static str>,
    field: Option<Field>,
    opts: FieldOpts,
    dimmed: bool,
    edit: &TextEdit,
    accessor: impl for<'a> Fn(&'a mut State) -> &'a mut TextEdit + 'static,
) -> El {
    let error = field.and_then(|field| s.error_for(field));
    let input = text_field(
        row_key,
        title,
        edit,
        accessor,
        opts.disabled(dimmed).error(error.is_some()),
    );
    dim(row_two(row_key, title, desc, error, input), dimmed)
}

/// A numeric text field row with an optional unit ("ms", "s").
#[allow(clippy::too_many_arguments)]
fn number_row(
    s: &State,
    row_key: &'static str,
    title: &'static str,
    desc: Option<&'static str>,
    field: Field,
    width: f32,
    unit: Option<&'static str>,
    dimmed: bool,
    edit: &TextEdit,
    accessor: impl for<'a> Fn(&'a mut State) -> &'a mut TextEdit + 'static,
) -> El {
    let error = s.error_for(field);
    let input = text_field(
        row_key,
        title,
        edit,
        accessor,
        FieldOpts::new(width)
            .mono()
            .disabled(dimmed)
            .error(error.is_some()),
    );
    let mut control = row().items_center().gap(6.0).child(input);
    if let Some(unit) = unit {
        control = control.child(
            el().h(FIELD_HEIGHT)
                .items_center()
                .child(text(unit).font(t::UNIT).color(t::ink_muted())),
        );
    }
    dim(row_two(row_key, title, desc, error, control), dimmed)
}

// ---------------------------------------------------------------- Notes apps

/// A small "Default" badge for the default notes app.
fn badge(label: &'static str) -> El {
    el().key("badge")
        .h(20.0)
        .px(7.0)
        .radius(6.0)
        .center()
        .fill(t::chosen_fill())
        .border(1.0, t::chosen_edge())
        .child(text(label).font(t::BADGE).color(t::amber()))
}

fn apps(s: &State) -> El {
    // Header: what the list means on the left, the Add button on the right (always in view).
    let intro = text("Apps that are on show up in the preview's destination picker. The default app files notes unless you pick another one there.".to_owned())
        .font(t::DESC)
        .color(t::ink_faint())
        .wrap()
        .grow(1.0)
        .min_w(0.0);
    let mut list = col().key("sink-cards").w_full().gap(10.0).child(
        row()
            .key("apps-head")
            .w_full()
            .px(12.0)
            .gap(12.0)
            .items_center()
            .child(intro)
            .child(add_app_button()),
    );
    if let Some(error) = s.sinks_error() {
        list = list.child(
            el().key("sinks-error").px(12.0).child(
                text(error.to_owned())
                    .font(t::ERROR)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }
    if s.draft.sinks.is_empty() {
        list = list.child(no_apps_card());
    }
    for instance in &s.draft.sinks {
        list = list.child(sink_card(s, instance));
    }
    pane_col("pane-apps", vec![list])
}

/// Shown instead of the app list while no notes app is configured.
fn no_apps_card() -> El {
    card(vec![col()
        .key("no-apps")
        .w_full()
        .px(12.0)
        .py(12.0)
        .gap(2.0)
        .child(
            text("No notes apps yet".to_owned())
                .font(t::ROW)
                .color(t::ink()),
        )
        .child(
            text("Add one below to choose where pushnote files your notes.".to_owned())
                .font(t::DESC)
                .color(t::ink_muted())
                .wrap(),
        )])
}

/// The button that opens the type chooser.
fn add_app_button() -> El {
    el().key("add-app")
        .role("button")
        .label("Add notes app")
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
        .on_press(|s: &mut State, _tx: &mut Tx| s.open_add())
        .child(
            text("+  Add notes app")
                .font(t::ADD_BUTTON)
                .color(t::ink_soft()),
        )
}

/// Accessor for a notes-app field's text edit (text and number fields).
fn sink_field_lens(
    id: String,
    key: String,
) -> impl for<'a> Fn(&'a mut State) -> Option<&'a mut TextEdit> + 'static {
    edit_access_opt(move |s: &mut State| {
        s.draft
            .field_control_mut(&id, &key)
            .and_then(FieldControl::edit_mut)
    })
}

/// Accessor for a notes-app's name.
fn sink_label_lens(
    id: String,
) -> impl for<'a> Fn(&'a mut State) -> Option<&'a mut TextEdit> + 'static {
    edit_access_opt(move |s: &mut State| {
        s.draft
            .instance_mut(&id)
            .map(|instance| &mut instance.label)
    })
}

/// Path- and code-like fields read better in the mono face.
fn mono_key(key: &str) -> bool {
    [
        "url",
        "dir",
        "file",
        "path",
        "command",
        "headers",
        "notebooks",
        "token",
        "host",
    ]
    .iter()
    .any(|needle| key.contains(needle))
}

fn sink_card(s: &State, instance: &SinkInstance) -> El {
    let id = instance.id.as_str();
    let is_default = s.draft.sink == id;
    let enabled = instance.enabled;
    let dimmed = !enabled;

    // Header: name, Default badge, Make default, enable switch, Remove.
    let name_error = s.sink_label_error(id);
    let name = text_field_opt(
        format!("name-{id}"),
        "App name",
        &instance.label,
        sink_label_lens(instance.id.clone()),
        FieldOpts::new(NAME_FIELD_W)
            .placeholder("Name")
            .error(name_error.is_some()),
    );
    let mut heading = row()
        .key("sink-row")
        .w_full()
        .px(12.0)
        .pt(10.0)
        .gap(8.0)
        .items_center()
        .child(name);
    if is_default {
        heading = heading.child(badge("Default"));
    }
    heading = heading.child(spacer());
    if !is_default {
        let target = instance.id.clone();
        heading = heading.child(ghost_small_button(
            format!("make-default-{id}"),
            "Make default",
            move |s, _tx| s.choose_default(&target),
        ));
    }
    let toggle_id = instance.id.clone();
    let toggle_label = if is_default {
        format!(
            "{} is the default app and always enabled",
            instance.label.text
        )
    } else {
        format!("Enable {}", instance.label.text)
    };
    let toggle = switch(
        format!("toggle-sink-{id}"),
        toggle_label,
        enabled,
        is_default,
        move |s, _tx| {
            let next = !s.draft.sink_enabled(&toggle_id);
            s.set_sink_enabled(&toggle_id, next);
        },
    );
    heading = heading.child(toggle);
    let remove_id = instance.id.clone();
    heading = heading.child(ghost_small_button(
        format!("remove-{id}"),
        "Remove",
        move |s, _tx| s.remove_sink(&remove_id),
    ));

    // Type line: the kind of app, then what it does (or why it can't be edited).
    let mut type_line = row()
        .key("type-line")
        .w_full()
        .px(12.0)
        .pt(3.0)
        .gap(7.0)
        .items_start()
        .child(
            text(instance.type_label.to_uppercase())
                .font(t::TYPE_TAG)
                .color(t::ink_muted())
                .pt(2.0),
        );
    if instance.missing_type {
        type_line = type_line.child(
            text(
                "This app type isn't available right now, so its settings can't be edited here."
                    .to_owned(),
            )
            .font(t::DESC)
            .color(t::error())
            .grow(1.0)
            .min_w(0.0)
            .wrap(),
        );
    } else if !instance.type_description.is_empty() {
        type_line = type_line.child(
            text(instance.type_description.clone())
                .font(t::DESC)
                .color(t::ink_faint())
                .grow(1.0)
                .min_w(0.0)
                .wrap(),
        );
    }

    let mut header = col()
        .key("sink-header")
        .w_full()
        .gap(4.0)
        .pb(8.0)
        .child(heading)
        .child(type_line);
    if let Some(error) = name_error {
        header = header.child(
            el().px(12.0).pt(2.0).child(
                text(error.to_owned())
                    .font(t::ERROR)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }

    let mut rows: Vec<El> = vec![header];
    for field in &instance.fields {
        rows.push(sink_field_row(s, instance, field, dimmed));
    }
    if instance.fields.is_empty() && !instance.missing_type {
        rows.push(
            row().key("no-fields").w_full().px(12.0).py(10.0).child(
                text("This app has no settings to fill in.".to_owned())
                    .font(t::DESC)
                    .color(t::ink_muted()),
            ),
        );
    }

    col().key(format!("sink-{id}")).w_full().child(card(rows))
}

/// One schema-driven field of a notes app: text, number, bool or choice.
fn sink_field_row(s: &State, instance: &SinkInstance, field: &SinkField, dimmed: bool) -> El {
    let inst_id = instance.id.clone();
    let key = field.spec.key.clone();
    let row_key = format!("field-{}-{}", instance.id, key);
    let title = field.spec.label.clone();
    let hint = field.spec.hint.clone();
    let error = s.sink_field_error(&inst_id, &key);

    match &field.control {
        FieldControl::Text(edit) => {
            let mut opts = FieldOpts::new(TEXT_FIELD_W)
                .disabled(dimmed)
                .error(error.is_some());
            if mono_key(&key) {
                opts = opts.mono();
            }
            let input = text_field_opt(
                &row_key,
                title.clone(),
                edit,
                sink_field_lens(inst_id.clone(), key.clone()),
                opts,
            );
            dim(
                row_two(&row_key, title, hint.as_deref(), error, input),
                dimmed,
            )
        }
        FieldControl::Number(edit) => {
            let input = text_field_opt(
                &row_key,
                title.clone(),
                edit,
                sink_field_lens(inst_id.clone(), key.clone()),
                FieldOpts::new(NUMBER_FIELD_W)
                    .mono()
                    .disabled(dimmed)
                    .error(error.is_some()),
            );
            dim(
                row_two(&row_key, title, hint.as_deref(), error, input),
                dimmed,
            )
        }
        FieldControl::Bool(on) => {
            let toggle_id = inst_id.clone();
            let toggle_key = key.clone();
            let toggle_label = format!("{}: {}", instance.label.text, title);
            let toggle = switch(
                format!("toggle-{}-{}", instance.id, key),
                toggle_label,
                *on,
                dimmed,
                move |s, _tx| {
                    if let Some(FieldControl::Bool(value)) =
                        s.draft.field_control_mut(&toggle_id, &toggle_key)
                    {
                        *value = !*value;
                    }
                    s.edited();
                },
            );
            dim(
                row_two(&row_key, title, hint.as_deref(), error, toggle),
                dimmed,
            )
        }
        FieldControl::Choice(selected) => {
            let options: &[FieldOption] = match &field.spec.kind {
                FieldKind::Choice(options) => options,
                _ => &[],
            };
            let choices: Vec<Choice> = options
                .iter()
                .map(|option| Choice::new(option.value.clone(), option.label.clone()))
                .collect();
            let picker_id = inst_id.clone();
            let picker_key = key.clone();
            let picker = pills(
                format!("choice-{}-{}", instance.id, key),
                choices,
                selected,
                dimmed,
                move |s, value: &str| {
                    if let Some(FieldControl::Choice(current)) =
                        s.draft.field_control_mut(&picker_id, &picker_key)
                    {
                        *current = value.to_owned();
                    }
                    s.edited();
                },
            );
            dim(
                row_two(&row_key, title, hint.as_deref(), error, picker),
                dimmed,
            )
        }
    }
}

/// The "Add notes app" chooser: a card over the window listing every type the daemon offers.
/// Picking one adds it to the draft; the scrim or Esc closes it.
pub fn chooser_layer(s: &State) -> El {
    let mut options = col()
        .key("chooser-list")
        .w_full()
        .gap(2.0)
        .max_h(380.0)
        .scroll(ScrollSpec::default());
    for sink_type in &s.meta.sink_types {
        let type_id = sink_type.id.clone();
        let mut option = col()
            .key(format!("type-{}", sink_type.id))
            .role("button")
            .label(format!("Add {}", sink_type.label))
            .w_full()
            .px(12.0)
            .py(9.0)
            .radius(10.0)
            .gap(2.0)
            .cursor(Cursor::Pointer)
            .hover_fill(t::wash_hover())
            .press_fill(t::wash_press())
            .focusable(true)
            .press_on_return()
            .focus_ring(2.0, 1.0, t::amber().alpha(0.5))
            .focus_ring_radius(12.0)
            .on_press(move |s: &mut State, _tx: &mut Tx| s.add_sink(&type_id))
            .child(
                text(sink_type.label.clone())
                    .font(t::CHOOSER_TITLE)
                    .color(t::ink()),
            );
        if !sink_type.description.is_empty() {
            option = option.child(
                text(sink_type.description.clone())
                    .font(t::DESC)
                    .color(t::ink_muted())
                    .wrap(),
            );
        }
        options = options.child(option);
    }

    let mut card_col = col()
        .key("chooser-card")
        .role("dialog")
        .label("Add notes app")
        .w(500.0)
        .gap(4.0)
        .px(16.0)
        .py(16.0)
        .radius(16.0)
        .fill(t::card())
        .border(1.0, t::card_edge())
        .shadow(14.0, 32.0, t::shadow())
        .shadow(2.0, 6.0, t::contact())
        // Claim presses on the card itself so only the scrim around it closes the chooser.
        .on_press(|_s: &mut State, _tx: &mut Tx| {})
        .child(text("Add notes app".to_owned()).font(t::WINDOW_TITLE).color(t::ink()))
        .child(
            text("Pick the kind of app to add. You can change its settings, name and default afterwards.".to_owned())
                .font(t::DESC)
                .color(t::ink_muted())
                .wrap(),
        )
        .child(el().h(8.0))
        .child(options)
        .child(el().h(8.0))
        .child(
            row().key("chooser-actions").w_full().items_center().child(spacer()).child(ghost_small_button(
                "chooser-cancel",
                "Cancel",
                |s: &mut State, _tx: &mut Tx| s.close_add(),
            )),
        );
    if s.meta.sink_types.is_empty() {
        card_col = card_col.child(
            text("The daemon reports no app types.".to_owned())
                .font(t::DESC)
                .color(t::error()),
        );
    }

    el().key("chooser-scrim")
        .pin(Some(0.0), Some(0.0), Some(0.0), Some(0.0))
        .fill(Color::BLACK.alpha(0.50))
        .center()
        .on_press(|s: &mut State, _tx: &mut Tx| s.close_add())
        .child(card_col)
}

// ---------------------------------------------------------------- Hotkey

/// A keycap in the Hotkey pane ("Ctrl", "Alt", "N").
fn hotkey_key(label: String) -> El {
    el().h(30.0)
        .min_w(30.0)
        .px(9.0)
        .radius(8.0)
        .center()
        .fill(t::key_fill())
        .border(1.0, t::key_edge())
        .child(text(label).font(t::HOTKEY_KEY).color(t::ink()))
}

/// The shortcut as keycaps; a "Disabled" pill for an empty accelerator; the raw value in the
/// error colour when it doesn't parse.
fn hotkey_current(s: &State) -> El {
    let raw = s.draft.hotkey_toggle.text.trim();
    if raw.is_empty() {
        return el()
            .key("hotkey-disabled")
            .h(30.0)
            .px(11.0)
            .radius(8.0)
            .center()
            .fill(t::pill())
            .border(1.0, t::pill_edge())
            .child(text("Disabled").font(t::SMALL_BUTTON).color(t::ink_muted()));
    }
    match hotkey::parse(raw) {
        Some(accel) => {
            let mut caps = row()
                .key("hotkey-keycaps")
                .items_center()
                .gap(6.0)
                .flex_wrap();
            for cap in accel.keycaps() {
                caps = caps.child(hotkey_key(cap));
            }
            caps
        }
        None => row().key("hotkey-invalid").items_center().gap(6.0).child(
            text(raw.to_owned())
                .font(t::INPUT_MONO)
                .color(t::error())
                .wrap(),
        ),
    }
}

fn hotkey_pane(s: &State) -> El {
    let raw = s.draft.hotkey_toggle.text.trim();
    let error = s.error_for(Field::Hotkey);
    let capturing = s.hotkey_capture.active;

    let record_label = if capturing {
        "Cancel recording"
    } else {
        "Record shortcut"
    };
    let record = quiet_button("hotkey-record", record_label, true, |s, _tx| {
        s.toggle_hotkey_capture()
    });
    let clear = quiet_button("hotkey-clear", "Clear", !raw.is_empty(), |s, _tx| {
        s.clear_hotkey()
    });

    let mut content = col().key("hotkey-controls").w_full().gap(10.0).child(
        row()
            .key("hotkey-current-row")
            .w_full()
            .min_h(34.0)
            .items_center()
            .gap(8.0)
            .child(hotkey_current(s))
            .child(spacer())
            .child(record)
            .child(clear),
    );
    if capturing {
        content = content.child(
            row()
                .key("hotkey-capture")
                .w_full()
                .items_center()
                .gap(8.0)
                .child(
                    el().key("hotkey-capture-dot")
                        .size(7.0, 7.0)
                        .radius(3.5)
                        .fill(t::amber()),
                )
                .child(text("Press keys…").font(t::MODEL_STATUS).color(t::ink()))
                .child(
                    el().h(24.0)
                        .px(7.0)
                        .radius(6.0)
                        .center()
                        .fill(t::key_fill())
                        .border(1.0, t::key_edge())
                        .child(text("Esc").font(t::KEYCAP).color(t::ink_soft())),
                )
                .child(text("to cancel").font(t::DESC).color(t::ink_muted())),
        );
        if let Some(hint) = &s.hotkey_capture.hint {
            content = content.child(
                el().key("hotkey-capture-hint")
                    .child(text(hint.clone()).font(t::DESC).color(t::amber()).wrap()),
            );
        }
    }
    if let Some(error) = error {
        content = content.child(
            el().key("hotkey-error").child(
                text(error.to_owned())
                    .font(t::ERROR)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }

    let shortcut = section(
        "hotkey-section",
        "Shortcut",
        vec![row_block(
            "row-hotkey-toggle",
            "Toggle recording",
            Some("Global shortcut for start, stop and cancel. Applied by the tray icon when you save; if another app already owns the combination, the tray shows it as unavailable."),
            content,
        )],
    );

    // What the tray's listener is actually doing right now (the tray and Settings share a process).
    let status_row = match &s.hotkey_status {
        HotkeyStatus::Unknown => None,
        HotkeyStatus::Active(accel) => Some(row_two(
            "row-hotkey-tray",
            "Tray",
            None,
            None,
            row()
                .key("hotkey-tray-state")
                .items_center()
                .gap(7.0)
                .child(
                    el().key("hotkey-tray-dot")
                        .size(6.0, 6.0)
                        .radius(3.0)
                        .fill(t::amber())
                        .a11y_hidden(),
                )
                .child(
                    text(format!("Grabbing {accel}"))
                        .font(t::MODEL_STATUS)
                        .color(t::ink_soft()),
                ),
        )),
        HotkeyStatus::Disabled => Some(row_two(
            "row-hotkey-tray",
            "Tray",
            None,
            None,
            row().key("hotkey-tray-state").items_center().child(
                text("No shortcut grabbed")
                    .font(t::MODEL_STATUS)
                    .color(t::ink_muted()),
            ),
        )),
        HotkeyStatus::Unavailable(reason) => Some(row_two(
            "row-hotkey-tray",
            "Tray",
            None,
            None,
            row()
                .key("hotkey-tray-state")
                .items_center()
                .gap(7.0)
                .child(
                    el().key("hotkey-tray-dot")
                        .size(6.0, 6.0)
                        .radius(3.0)
                        .fill(t::error())
                        .a11y_hidden(),
                )
                .child(
                    text(format!("Unavailable — {reason}"))
                        .font(t::MODEL_STATUS)
                        .color(t::error())
                        .max_w(330.0)
                        .wrap(),
                ),
        )),
    };
    let mut sections = vec![shortcut];
    if let Some(row) = status_row {
        sections.push(section("hotkey-status-section", "Tray status", vec![row]));
    }
    let mut body = col()
        .key("hotkey-body")
        .w_full()
        .gap(10.0)
        .children(sections);
    body = body.child(
        text("Default is Meta+Alt+N. Ctrl+Alt+N is a common alternative — handy when Meta is taken by the desktop or a key is broken.".to_owned())
            .key("hotkey-default-note")
            .font(t::DESC)
            .color(t::ink_muted())
            .wrap(),
    );
    pane_col("pane-hotkey", vec![body])
}

// ---------------------------------------------------------------- Audio

/// Hint under the speech threshold title.
const THRESHOLD_HINT: &str = "RMS amplitude of a 100 ms block (int16 scale). Lower = more sensitive. Default 350 ≈ −39 dBFS.";

/// The speech threshold: slider (0–2000, step 10), an exact-value field, and the level in dBFS.
fn threshold_row(s: &State) -> El {
    let error = s.error_for(Field::SpeechThreshold);
    let parsed = parse_speech_threshold(&s.draft.speech_threshold.text);
    let value = speech_threshold_slider_value(&s.draft.speech_threshold.text);
    let slider = slider(
        SliderSpec {
            key: "slider-speech-threshold",
            label: "Speech threshold",
            value,
            min: SPEECH_THRESHOLD_MIN,
            max: SPEECH_THRESHOLD_MAX,
            step: SPEECH_THRESHOLD_STEP,
        },
        |s: &mut State, value: i64| s.set_speech_threshold(value),
        |s: &mut State, delta: i32| s.nudge_speech_threshold(delta),
        |s: &mut State, end: bool| s.limit_speech_threshold(end),
    );
    let field = text_field(
        "field-speech-threshold",
        "Speech threshold value",
        &s.draft.speech_threshold,
        edit_access(|s: &mut State| &mut s.draft.speech_threshold),
        FieldOpts::new(64.0)
            .mono()
            .placeholder("350")
            .error(error.is_some()),
    );
    let dbfs = match parsed {
        Some(level) if (SPEECH_THRESHOLD_MIN..=SPEECH_THRESHOLD_MAX).contains(&level) => {
            dbfs_text(level)
        }
        _ => "—".to_owned(),
    };
    let mut body = col()
        .key("row-speech-threshold")
        .w_full()
        .px(12.0)
        .py(11.0)
        .gap(3.0)
        .child(text("Speech threshold").font(t::ROW).color(t::ink()))
        .child(
            text(THRESHOLD_HINT)
                .font(t::DESC)
                .color(t::ink_muted())
                .wrap(),
        )
        .child(el().h(5.0))
        .child(
            row()
                .key("threshold-controls")
                .w_full()
                .items_center()
                .gap(10.0)
                .child(slider)
                .child(field)
                .child(
                    text(dbfs)
                        .key("threshold-dbfs")
                        .w(84.0)
                        .font(t::DBFS)
                        .color(t::ink_muted()),
                ),
        );
    if let Some(error) = error {
        body = body.child(
            text(error.to_owned())
                .font(t::ERROR)
                .color(t::error())
                .wrap(),
        );
    }
    body
}

/// Where kept recordings go. Dimmed and locked while Keep recordings is off.
fn keep_dir_row(s: &State) -> El {
    let enabled = s.draft.keep_audio;
    let error = s.error_for(Field::KeepDir);
    let default_keep_dir = if cfg!(windows) {
        "%LOCALAPPDATA%/pushnote/audio"
    } else {
        DEFAULT_KEEP_DIR
    };
    let field = text_field(
        "field-keep-dir",
        "Recordings folder",
        &s.draft.keep_dir,
        edit_access(|s: &mut State| &mut s.draft.keep_dir),
        FieldOpts::new(260.0)
            .mono()
            .placeholder(default_keep_dir)
            .disabled(!enabled)
            .error(error.is_some()),
    );
    let mut control = col().gap(4.0).items_end().child(field);
    let home = crate::ui::home_dir();
    if let Some(resolved) = expand_home(&s.draft.keep_dir.text, &home) {
        control = control.child(
            text(format!("→ {resolved}"))
                .key("keep-dir-resolved")
                .max_w(260.0)
                .font(t::FOOT_MONO)
                .color(t::ink_faint())
                .truncate_middle(),
        );
    }
    let desc = "Kept recordings move here as YYYY-MM-DD_HHMMSS_<id>.wav. A folder on disk, not the runtime temp dir.";
    let dimmed = !enabled && error.is_none();
    dim(
        row_two(
            "row-keep-dir",
            "Recordings folder",
            Some(desc),
            error,
            control,
        ),
        dimmed,
    )
}

fn audio(s: &State) -> El {
    let current = s.draft.audio_source.text.trim().to_owned();
    let mut choices: Vec<Choice> = s
        .meta
        .audio_sources
        .iter()
        .map(|source| Choice::new(source.id.clone(), source.label.clone()))
        .collect();
    if !current.is_empty() && !choices.iter().any(|choice| choice.id == current) {
        choices.insert(0, Choice::new(current.clone(), short(&current, 38)));
    }
    if choices.is_empty() {
        choices.push(Choice::new(String::new(), "System default".to_owned()));
    }
    let picker = pills("audio-sources", choices, &current, false, |s, id| {
        s.draft.audio_source.replace_text(id);
        s.edited();
    });
    let source_field = text_field(
        "field-audio-source",
        "Microphone device",
        &s.draft.audio_source,
        edit_access(|s: &mut State| &mut s.draft.audio_source),
        FieldOpts::new(320.0)
            .mono()
            .placeholder("Leave empty for the system default"),
    );
    let microphone = section(
        "mic-section",
        "Microphone",
        vec![row_block(
            "row-audio-source",
            "Input device",
            Some(if cfg!(windows) {
                "The Windows WASAPI input pushnote records from. Pick a device, or paste its id."
            } else {
                "The PipeWire or ALSA source pushnote records from. Pick a device, or paste its id."
            }),
            col().gap(9.0).child(picker).child(source_field),
        )],
    );

    let keep_audio = switch(
        "toggle-keep-audio".to_owned(),
        "Keep recordings".to_owned(),
        s.draft.keep_audio,
        false,
        |s, _tx| {
            s.draft.keep_audio = !s.draft.keep_audio;
            s.edited();
        },
    );
    let capture = section(
        "capture-section",
        "Capture",
        vec![
            threshold_row(s),
            number_row(
                s,
                "row-silence-hold",
                "Silence hold",
                Some("Stop recording after this long without speech."),
                Field::SilenceHold,
                92.0,
                Some("ms"),
                false,
                &s.draft.silence_hold_ms,
                edit_access(|s: &mut State| &mut s.draft.silence_hold_ms),
            ),
            number_row(
                s,
                "row-max-seconds",
                "Max length",
                Some("Longest a single recording can run."),
                Field::MaxSeconds,
                92.0,
                Some("s"),
                false,
                &s.draft.max_seconds,
                edit_access(|s: &mut State| &mut s.draft.max_seconds),
            ),
            number_row(
                s,
                "row-startup-skip",
                "Startup skip",
                Some("Audio ignored at the start of each recording, while the stream settles."),
                Field::StartupSkip,
                92.0,
                Some("s"),
                false,
                &s.draft.startup_skip_s,
                edit_access(|s: &mut State| &mut s.draft.startup_skip_s),
            ),
            row_two(
                "row-keep-audio",
                "Keep recordings",
                Some("Keep the WAV file after the note is saved."),
                None,
                keep_audio,
            ),
            keep_dir_row(s),
        ],
    );

    pane_col("pane-audio", vec![microphone, capture])
}

// ---------------------------------------------------------------- Speech to text

fn device_label(id: &str) -> String {
    match id {
        "cuda" => "CUDA (GPU)".into(),
        "cpu" => "CPU".into(),
        other => other.to_owned(),
    }
}

/// A small amber dot before "Downloaded" (matches the dots on cached model pills).
fn cached_dot() -> El {
    el().key("stt-dot")
        .size(6.0, 6.0)
        .radius(3.0)
        .fill(t::amber())
        .a11y_hidden()
}

/// A spinner and a line of text ("Downloading medium…").
fn activity_line(key: &'static str, label: String, color: Color) -> El {
    row()
        .key(key)
        .w_full()
        .items_center()
        .gap(7.0)
        .child(spinner(format!("{key}-spin")))
        .child(
            text(label)
                .font(t::DESC)
                .color(color)
                .grow(1.0)
                .min_w(0.0)
                .wrap(),
        )
}

/// The cache / download panel under the model picker. Covers the selected model's state, the
/// Download button, any download running for another model, the latest job's failure, a refused
/// request, and where the daemon caches models.
fn model_status_area(s: &State, selected: &str) -> El {
    let data = s.stt.data.as_ref();
    let fetch_error = s.stt.fetch_error.as_deref();
    let download_error = s.stt.download_error.as_deref();
    if data.is_none() && fetch_error.is_none() && download_error.is_none() {
        return el().key("stt-status-none").h(0.0);
    }
    let selected = selected.trim();
    let status = s.stt_status(selected);
    let requesting_this = !selected.is_empty() && s.stt.requesting.as_deref() == Some(selected);
    let mut lines: Vec<El> = Vec::new();

    // The selected model: Downloaded, Downloading, or Not downloaded + Download.
    let mut left = row()
        .key("stt-selected-state")
        .grow(1.0)
        .min_w(0.0)
        .items_center()
        .gap(7.0);
    match status {
        ModelStatus::Downloaded => {
            left = left.child(cached_dot()).child(
                text("Downloaded")
                    .font(t::MODEL_STATUS)
                    .color(t::ink_soft()),
            );
        }
        ModelStatus::Downloading => {
            left = left.child(spinner("stt-spinner-selected")).child(
                text(format!("Downloading {selected}…"))
                    .font(t::MODEL_STATUS)
                    .color(t::ink())
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap(),
            );
        }
        ModelStatus::NotDownloaded if requesting_this => {
            left = left.child(spinner("stt-spinner-selected")).child(
                text("Starting download…".to_owned())
                    .font(t::MODEL_STATUS)
                    .color(t::ink())
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap(),
            );
        }
        ModelStatus::NotDownloaded => {
            left = left.child(
                text("Not downloaded")
                    .font(t::MODEL_STATUS)
                    .color(t::ink_muted()),
            );
        }
        ModelStatus::Empty | ModelStatus::Unknown => {}
    }
    if !matches!(status, ModelStatus::Empty | ModelStatus::Unknown) {
        let mut line = row()
            .key("stt-selected")
            .w_full()
            .items_center()
            .gap(10.0)
            .child(left);
        if matches!(
            status,
            ModelStatus::NotDownloaded | ModelStatus::Downloading
        ) {
            // While a download runs the button stays in place but disabled.
            let can = s.stt_can_download(selected);
            line = line.child(small_primary_button(
                "download-model",
                "Download",
                can,
                |s: &mut State, _tx: &mut Tx| {
                    let model = s.draft.stt_model.text.trim().to_owned();
                    s.request_download(&model);
                },
            ));
        }
        lines.push(line);
    }

    // A download (or a request not yet answered) for another model while this one is idle.
    if let Some(job) = s.stt_active_job() {
        if job.model != selected {
            lines.push(activity_line(
                "stt-job",
                format!("Downloading {}…", job.model),
                t::ink_soft(),
            ));
        }
    } else if let Some(pending) = &s.stt.requesting {
        if pending != selected {
            lines.push(activity_line(
                "stt-pending",
                format!("Starting download of {pending}…"),
                t::ink_muted(),
            ));
        }
    }

    // The latest job's failure (the daemon keeps it until the next download starts).
    if let Some(job) = data
        .and_then(|data| data.job.as_ref())
        .filter(|job| job.state == DownloadState::Error)
    {
        let message = job
            .error
            .clone()
            .unwrap_or_else(|| "the download failed".to_owned());
        let line = if job.model == selected {
            format!("Download failed: {message}")
        } else {
            format!("Download of {} failed: {message}", job.model)
        };
        lines.push(
            el().key("stt-job-error")
                .child(text(line).font(t::DESC).color(t::error()).wrap()),
        );
    }

    // A refused stt.download call, then a failed cache check.
    if let Some(error) = download_error {
        lines.push(
            el().key("stt-download-error").child(
                text(error.to_owned())
                    .font(t::DESC)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }
    if let Some(error) = fetch_error {
        lines.push(
            el().key("stt-fetch-error").child(
                text(error.to_owned())
                    .font(t::DESC)
                    .color(t::error())
                    .wrap(),
            ),
        );
    }

    // Where models live on disk.
    if let Some(dir) = data
        .map(|data| data.download_dir.as_str())
        .filter(|dir| !dir.is_empty())
    {
        lines.push(
            el().key("stt-download-dir").child(
                text(format!("Models are cached in {dir}"))
                    .font(t::FOOT_MONO)
                    .color(t::ink_faint())
                    .w_full()
                    .truncate_middle(),
            ),
        );
    }

    if lines.is_empty() {
        return el().key("stt-status-none").h(0.0);
    }
    col()
        .key("stt-status")
        .w_full()
        .gap(6.0)
        .px(11.0)
        .py(9.0)
        .radius(10.0)
        .fill(t::pill())
        .border(1.0, t::pill_edge())
        .children(lines)
}

fn stt(s: &State) -> El {
    let model_now = s.draft.stt_model.text.trim().to_owned();
    let mut model_choices: Vec<Choice> = Choice::from_ids(&s.meta.stt_models, str::to_owned)
        .into_iter()
        .map(|choice| {
            let cached = s.stt_cached(&choice.id);
            choice.dot(cached)
        })
        .collect();
    if !model_now.is_empty() && !model_choices.iter().any(|choice| choice.id == model_now) {
        let cached = s.stt_cached(&model_now);
        model_choices.insert(
            0,
            Choice::new(model_now.clone(), model_now.clone()).dot(cached),
        );
    }
    let model_picker = pills("stt-models", model_choices, &model_now, false, |s, id| {
        s.draft.stt_model.replace_text(id);
        s.edited();
    });
    let model_error = s.error_for(Field::SttModel);
    let model_field = text_field(
        "field-stt-model",
        "Model",
        &s.draft.stt_model,
        edit_access(|s: &mut State| &mut s.draft.stt_model),
        FieldOpts::new(240.0)
            .mono()
            .placeholder("Model name")
            .error(model_error.is_some()),
    );
    let mut model_content = col().gap(9.0).child(model_picker).child(model_field);
    if let Some(error) = model_error {
        model_content = model_content.child(
            text(error.to_owned())
                .font(t::ERROR)
                .color(t::error())
                .wrap(),
        );
    }
    model_content = model_content.child(model_status_area(s, &model_now));
    let model_block = row_block(
        "row-stt-model",
        "Model",
        Some("The Whisper model the daemon keeps loaded. Larger models are more accurate and slower to load — download one now to skip the wait on the first note."),
        model_content,
    );

    let device_now = s.draft.stt_device.clone();
    let device_ids = if s.meta.stt_devices.is_empty() {
        vec!["cuda".to_owned(), "cpu".to_owned()]
    } else {
        s.meta.stt_devices.clone()
    };
    let mut device_choices = Choice::from_ids(&device_ids, device_label);
    if !device_now.is_empty() && !device_choices.iter().any(|choice| choice.id == device_now) {
        device_choices.push(Choice::new(device_now.clone(), device_label(&device_now)));
    }
    let device_picker = pills(
        "stt-devices",
        device_choices,
        &device_now,
        false,
        |s, id| {
            s.draft.stt_device = id.to_owned();
            s.edited();
        },
    );
    let device_row = row_two(
        "row-stt-device",
        "Device",
        Some("CUDA runs the model on the GPU; CPU is the slower fallback."),
        None,
        device_picker,
    );

    let compute_now = s.draft.stt_compute_type.clone();
    let mut compute_choices = Choice::from_ids(&s.meta.stt_compute_types, str::to_owned);
    if compute_choices.is_empty() {
        compute_choices = Choice::from_ids(
            &[
                "float16".to_owned(),
                "int8_float16".into(),
                "int8".into(),
                "float32".into(),
            ],
            str::to_owned,
        );
    }
    if !compute_now.is_empty()
        && !compute_choices
            .iter()
            .any(|choice| choice.id == compute_now)
    {
        compute_choices.push(Choice::new(compute_now.clone(), compute_now.clone()));
    }
    let compute_picker = pills(
        "stt-compute",
        compute_choices,
        &compute_now,
        false,
        |s, id| {
            s.draft.stt_compute_type = id.to_owned();
            s.edited();
        },
    );
    let compute_row = row_two(
        "row-stt-compute",
        "Precision",
        Some("Numeric precision for the model. float16 is fastest on a CUDA GPU."),
        None,
        compute_picker,
    );

    let language_error = s.error_for(Field::SttLanguage);
    let language_field = text_field(
        "field-stt-language",
        "Language",
        &s.draft.stt_language,
        edit_access(|s: &mut State| &mut s.draft.stt_language),
        FieldOpts::new(110.0)
            .placeholder("en")
            .error(language_error.is_some()),
    );
    let language_row = row_two(
        "row-stt-language",
        "Language",
        Some("Language code, for example en."),
        language_error,
        language_field,
    );

    pane_col(
        "pane-stt",
        vec![section(
            "engine-section",
            "Engine",
            vec![model_block, device_row, compute_row, language_row],
        )],
    )
}

// ---------------------------------------------------------------- Preview & outbox

fn preview_mode_label(id: &str) -> String {
    match id {
        "overlay" => "Overlay card".into(),
        "auto" => "Auto".into(),
        "kdialog" => "KDialog".into(),
        "none" => "Off".into(),
        other => other.to_owned(),
    }
}

fn preview(s: &State) -> El {
    let mode_now = s.draft.preview_mode.clone();
    let mode_ids = if s.meta.preview_modes.is_empty() {
        vec![
            "overlay".to_owned(),
            "auto".into(),
            "kdialog".into(),
            "none".into(),
        ]
    } else {
        s.meta.preview_modes.clone()
    };
    let mut mode_choices = Choice::from_ids(&mode_ids, preview_mode_label);
    if !mode_now.is_empty() && !mode_choices.iter().any(|choice| choice.id == mode_now) {
        mode_choices.push(Choice::new(mode_now.clone(), preview_mode_label(&mode_now)));
    }
    let mode_picker = pills("preview-modes", mode_choices, &mode_now, false, |s, id| {
        s.draft.preview_mode = id.to_owned();
        s.edited();
    });
    let mode_block = row_block(
        "row-preview-mode",
        "Show the preview as",
        Some("How a transcript is shown before it's filed."),
        mode_picker,
    );

    let preview_section = section(
        "preview-section",
        "Preview",
        vec![
            mode_block,
            field_row(
                s,
                "row-overlay-bin",
                "Overlay program",
                Some("Program to run for the preview card. Leave empty to use pushnote-overlay from PATH."),
                None,
                FieldOpts::new(260.0).mono().placeholder("pushnote-overlay"),
                false,
                &s.draft.overlay_bin,
                edit_access(|s: &mut State| &mut s.draft.overlay_bin),
            ),
            number_row(
                s,
                "row-preview-timeout",
                "Auto-save after",
                Some("Save the preview as-is after this long without input. 0 turns it off."),
                Field::PreviewTimeout,
                92.0,
                Some("s"),
                false,
                &s.draft.preview_timeout_s,
                edit_access(|s: &mut State| &mut s.draft.preview_timeout_s),
            ),
        ],
    );

    let outbox_section = section(
        "outbox-section",
        "Outbox & retries",
        vec![
            number_row(
                s,
                "row-outbox-poll",
                "Outbox check every",
                Some("How often notes waiting in the outbox are retried."),
                Field::OutboxPoll,
                92.0,
                Some("s"),
                false,
                &s.draft.outbox_poll_seconds,
                edit_access(|s: &mut State| &mut s.draft.outbox_poll_seconds),
            ),
            field_row(
                s,
                "row-backoff-s",
                "Retry delays",
                Some("Seconds to wait between retries, comma-separated."),
                Some(Field::OutboxBackoff),
                FieldOpts::new(260.0)
                    .mono()
                    .placeholder("5, 15, 60, 300, 900, 3600"),
                false,
                &s.draft.backoff_s,
                edit_access(|s: &mut State| &mut s.draft.backoff_s),
            ),
        ],
    );

    pane_col("pane-preview", vec![preview_section, outbox_section])
}

// ---------------------------------------------------------------- Updates

/// The install button's label: Windows starts the installer, Linux only saves the package.
fn install_button_label() -> &'static str {
    if cfg!(windows) {
        "Install update"
    } else {
        "Download update"
    }
}

/// What the install request is doing while it is in flight.
fn install_progress_text() -> &'static str {
    if cfg!(windows) {
        "Downloading and starting the installer… Pushnote will restart."
    } else {
        "Downloading the update package…"
    }
}

/// An amber (or red) dot and a headline for a status row.
fn update_headline(dot: Color, label: String, ink: Color) -> El {
    row()
        .key("update-status")
        .items_center()
        .gap(7.0)
        .child(
            el().key("update-dot")
                .size(6.0, 6.0)
                .radius(3.0)
                .fill(dot)
                .a11y_hidden(),
        )
        .child(text(label).font(t::ROW).color(ink).wrap())
}

/// An amber dot and a line of text for a finished install step.
fn install_done_line(key: &'static str, label: String) -> El {
    row()
        .key(key)
        .w_full()
        .items_center()
        .gap(7.0)
        .child(
            el().key("dot")
                .size(6.0, 6.0)
                .radius(3.0)
                .fill(t::amber())
                .a11y_hidden(),
        )
        .child(
            text(label)
                .font(t::MODEL_STATUS)
                .color(t::ink_soft())
                .grow(1.0)
                .min_w(0.0)
                .wrap(),
        )
}

/// The "Latest release" row's wording for a finished check: (headline, description).
/// A newer tag whose platform assets aren't published yet reads as still being published,
/// never as up to date.
fn update_check_text(info: &crate::model::UpdateInfo, fallback_current: &str) -> (String, String) {
    let current = if info.current.is_empty() {
        fallback_current.to_owned()
    } else {
        version_label(&info.current)
    };
    let (headline, mut desc) = if info.has_update {
        (
            format!("Update available: {}", version_label(&info.latest)),
            format!("You're on {current}."),
        )
    } else if info.pending {
        (
            format!(
                "Update {} is still being published",
                version_label(&info.latest)
            ),
            "The release is up but this platform's download isn't ready yet — check again in a few minutes.".to_owned(),
        )
    } else {
        (
            format!("You're up to date ({current})"),
            "That's the latest release on GitHub.".to_owned(),
        )
    };
    if let Some(at) = checked_at_text(&info.checked_at) {
        desc.push_str(&format!(" Checked {at}."));
    }
    (headline, desc)
}

/// The "Latest release" row: (headline, description, error) for the current check state.
fn update_status(s: &State) -> (El, Option<String>, Option<String>) {
    if s.updates.checking {
        return (
            row()
                .key("update-status")
                .items_center()
                .gap(7.0)
                .child(spinner("update-spin"))
                .child(text("Checking…").font(t::ROW).color(t::ink()).wrap()),
            Some("Asking GitHub for the latest release.".into()),
            None,
        );
    }
    match &s.updates.result {
        None => (
            text("Not checked yet")
                .key("update-status")
                .font(t::ROW)
                .color(t::ink_soft())
                .wrap(),
            Some("Press Check for updates to ask GitHub for the latest release.".into()),
            None,
        ),
        Some(Ok(info)) => {
            let (headline, desc) = update_check_text(info, &s.current_version());
            let ink = if info.pending && !info.has_update {
                t::ink_soft()
            } else {
                t::ink()
            };
            (update_headline(t::amber(), headline, ink), Some(desc), None)
        }
        Some(Err(error)) => (
            update_headline(t::error(), "Couldn't check for updates".into(), t::ink()),
            None,
            Some(error.clone()),
        ),
    }
}

fn updates(s: &State) -> El {
    let version = el()
        .key("current-version")
        .h(28.0)
        .px(10.0)
        .radius(8.0)
        .center()
        .fill(t::pill())
        .border(1.0, t::pill_edge())
        .child(
            text(s.current_version())
                .font(t::INPUT_MONO)
                .color(t::ink_soft()),
        );
    let version_row = row_two(
        "row-current-version",
        "Current version",
        Some("The Pushnote version this daemon is running."),
        None,
        version,
    );

    let (headline, desc, error) = update_status(s);
    let release_row = row_with(
        "row-latest-release",
        headline,
        desc.as_deref(),
        error.as_deref(),
        small_primary_button(
            "check-updates",
            "Check for updates",
            !s.updates.checking && !s.updates.installing,
            |s: &mut State, _tx: &mut Tx| s.request_update_check(),
        ),
    );

    let mut sections = vec![section(
        "release-section",
        "Release",
        vec![version_row, release_row],
    )];
    if let Some(install) = install_section(s) {
        sections.push(install);
    }

    let auto = switch(
        "toggle-updates-auto".to_owned(),
        "Auto-check for updates".to_owned(),
        s.draft.updates_auto_check,
        false,
        |s, _tx| {
            s.draft.updates_auto_check = !s.draft.updates_auto_check;
            s.edited();
        },
    );
    sections.push(section(
        "updates-auto-section",
        "Automatic checks",
        vec![row_two(
            "row-updates-auto",
            "Auto-check for updates",
            Some("Checks GitHub Releases on startup and daily. No account or telemetry."),
            None,
            auto,
        )],
    ));

    pane_col("pane-updates", sections)
}

/// The Install card, shown while a newer release is available: the install button, the release
/// page link, and whatever the last install attempt reported.
fn install_section(s: &State) -> Option<El> {
    let info = s.update_info().filter(|info| info.has_update)?;
    let installing = s.updates.installing;
    let done = matches!(s.updates.install, Some(Ok(_)));
    let install = primary_button(
        "install-update",
        install_button_label(),
        !installing && !done,
        |s: &mut State, _tx: &mut Tx| s.request_install(),
    );
    let mut actions = row()
        .key("install-actions")
        .w_full()
        .items_center()
        .gap(8.0)
        .child(install);

    let url = info.release_url.trim().to_owned();
    if !url.is_empty() {
        let target = url.clone();
        actions = actions.child(ghost_button(
            "release-page",
            "Release page",
            move |s: &mut State, tx: &mut Tx| match tx.open_url(&target) {
                Ok(()) => s.set_update_link_error(None),
                Err(err) => {
                    s.set_update_link_error(Some(format!("Couldn't open the release page: {err}")))
                }
            },
        ));
    }

    let mut content = col()
        .key("install-content")
        .w_full()
        .gap(8.0)
        .child(actions);
    if !url.is_empty() {
        content = content.child(
            el().key("release-url").w_full().child(
                text(url)
                    .font(t::FOOT_MONO)
                    .color(t::ink_faint())
                    .w_full()
                    .truncate_middle(),
            ),
        );
    }
    if let Some(error) = &s.updates.link_error {
        content = content.child(
            el().key("release-error").w_full().child(
                text(error.clone())
                    .font(t::ERROR)
                    .color(t::error())
                    .w_full()
                    .wrap(),
            ),
        );
    }
    if let Some(status) = install_status(s) {
        content = content.child(status);
    }

    let desc = if cfg!(windows) {
        "Downloads the installer from GitHub Releases and starts it. Pushnote closes and reopens when the installer finishes."
    } else {
        "Downloads the update package from GitHub Releases. Nothing changes until you run the install command in a terminal."
    };
    Some(section(
        "install-section",
        "Install",
        vec![row_block(
            "row-install-update",
            "Install update",
            Some(desc),
            content,
        )],
    ))
}

/// The code-ish box under the install button: progress, the downloaded path and install
/// command (with Copy), or the error.
fn install_status(s: &State) -> Option<El> {
    let mut lines: Vec<El> = Vec::new();
    if s.updates.installing {
        lines.push(activity_line(
            "install-progress",
            install_progress_text().to_owned(),
            t::ink(),
        ));
    } else if let Some(install) = &s.updates.install {
        match install {
            Ok(result) => {
                let version = version_label(&result.version);
                if result.installing {
                    let label = if result.version.is_empty() {
                        "Installer started — Pushnote will restart.".to_owned()
                    } else {
                        format!("Starting the installer for {version} — Pushnote will restart.")
                    };
                    lines.push(install_done_line("install-started", label));
                } else if result.downloaded || !result.path.is_empty() || !result.command.is_empty()
                {
                    let label = if result.version.is_empty() {
                        "Downloaded the update.".to_owned()
                    } else {
                        format!("Downloaded {version}.")
                    };
                    lines.push(install_done_line("install-downloaded", label));
                    if !result.path.is_empty() {
                        lines.push(
                            el().key("install-path").w_full().child(
                                text(result.path.clone())
                                    .font(t::FOOT_MONO)
                                    .color(t::ink_muted())
                                    .w_full()
                                    .truncate_middle(),
                            ),
                        );
                    }
                    if !result.command.is_empty() {
                        let command = result.command.clone();
                        let copy_label = if s.updates.copied { "Copied" } else { "Copy" };
                        lines.push(
                            el().key("install-command-hint").w_full().child(
                                text("Run this in a terminal to install it:".to_owned())
                                    .font(t::DESC)
                                    .color(t::ink_muted())
                                    .w_full()
                                    .wrap(),
                            ),
                        );
                        lines.push(
                            row()
                                .key("install-command")
                                .w_full()
                                .items_center()
                                .gap(8.0)
                                .px(9.0)
                                .py(5.0)
                                .radius(8.0)
                                .fill(t::input_fill())
                                .border(1.0, t::input_edge())
                                .child(
                                    text(command.clone())
                                        .font(t::INPUT_MONO)
                                        .color(t::ink_soft())
                                        .grow(1.0)
                                        .min_w(0.0)
                                        .wrap(),
                                )
                                .child(ghost_small_button(
                                    "copy-install-command",
                                    copy_label,
                                    move |s: &mut State, tx: &mut Tx| {
                                        tx.copy(command.clone());
                                        s.mark_install_copied();
                                    },
                                )),
                        );
                    }
                } else {
                    let label = if result.version.is_empty() {
                        "The update is ready.".to_owned()
                    } else {
                        format!("The update {version} is ready.")
                    };
                    lines.push(install_done_line("install-done", label));
                }
            }
            Err(error) => {
                let lead = if cfg!(windows) {
                    "Couldn't install the update"
                } else {
                    "Couldn't download the update"
                };
                lines.push(
                    el().key("install-error").w_full().child(
                        text(format!("{lead}: {error}"))
                            .font(t::ERROR)
                            .color(t::error())
                            .w_full()
                            .wrap(),
                    ),
                );
            }
        }
    }
    if lines.is_empty() {
        return None;
    }
    Some(
        col()
            .key("install-status")
            .w_full()
            .gap(6.0)
            .px(11.0)
            .py(9.0)
            .radius(10.0)
            .fill(t::pill())
            .border(1.0, t::pill_edge())
            .children(lines),
    )
}

/// Shorten a long id for a pill label.
fn short(raw: &str, max_chars: usize) -> String {
    if raw.chars().count() <= max_chars {
        return raw.to_owned();
    }
    let mut out: String = raw.chars().take(max_chars.saturating_sub(1)).collect();
    out.push('…');
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{InstallResult, UpdateInfo};
    use std::sync::mpsc;

    fn update_info(has_update: bool) -> UpdateInfo {
        UpdateInfo {
            current: "0.2.2".into(),
            latest: if has_update { "v0.2.3" } else { "v0.2.2" }.into(),
            has_update,
            pending: false,
            release_url: "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3".into(),
            checked_at: "2026-12-23T14:05:07-06:00".into(),
        }
    }

    /// A newer tag whose platform assets aren't published yet.
    fn pending_info() -> UpdateInfo {
        UpdateInfo {
            current: "0.2.2".into(),
            latest: "v0.2.5".into(),
            has_update: false,
            pending: true,
            release_url: "https://github.com/MikeCase/pushnote/releases/tag/v0.2.5".into(),
            checked_at: "2026-12-23T14:05:07-06:00".into(),
        }
    }

    fn updates_state(result: Option<Result<UpdateInfo, String>>) -> State {
        let (tx, _rx) = mpsc::channel();
        let mut state = State::new(tx);
        state.pane = Pane::Updates;
        state.meta = crate::model::Meta::from_value(&serde_json::json!({"version": "0.2.2"}));
        state.updates.result = result;
        state
    }

    #[test]
    fn updates_pane_builds_in_every_state() {
        let mut state = updates_state(None);
        let _ = pane(&state);
        state.updates.checking = true;
        let _ = pane(&state);

        let state = updates_state(Some(Ok(update_info(false))));
        let _ = pane(&state);

        // Still publishing: no Install card (has_update is false), just the status row.
        let pending_state = updates_state(Some(Ok(pending_info())));
        let _ = pane(&pending_state);
        assert!(
            install_section(&pending_state).is_none(),
            "nothing to install while the release is still being published"
        );

        let mut state = updates_state(Some(Ok(update_info(true))));
        let _ = pane(&state);
        state.updates.installing = true;
        let _ = pane(&state);
        state.updates.installing = false;
        state.set_update_link_error(Some(
            "Couldn't open the release page: not a valid link".into(),
        ));
        let _ = pane(&state);

        state.on_install_result(Ok(InstallResult {
            version: "v0.2.3".into(),
            installing: false,
            downloaded: true,
            path: "/home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
            command: "sudo apt install /home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
        }));
        let _ = pane(&state);
        state.mark_install_copied();
        let _ = pane(&state);

        state.on_install_result(Err("download failed: read timed out".into()));
        let _ = pane(&state);

        state.on_install_result(Ok(InstallResult {
            version: "v0.2.3".into(),
            installing: true,
            downloaded: false,
            path: String::new(),
            command: String::new(),
        }));
        let _ = pane(&state);

        let state = updates_state(Some(Err("network error: timed out".into())));
        let _ = pane(&state);
    }

    #[test]
    fn update_status_text_distinguishes_pending_from_up_to_date() {
        let pending = update_check_text(&pending_info(), "v0.2.2");
        assert_eq!(pending.0, "Update v0.2.5 is still being published");
        assert_eq!(
            pending.1,
            "The release is up but this platform's download isn't ready yet — check again in a few minutes. Checked 2026-12-23 14:05."
        );
        assert!(
            !pending.0.contains("up to date") && !pending.1.contains("latest release"),
            "pending must not read as up to date: {pending:?}"
        );

        let current = update_info(false);
        let up_to_date = update_check_text(&current, "v0.2.2");
        assert_eq!(up_to_date.0, "You're up to date (v0.2.2)");
        assert_eq!(
            up_to_date.1,
            "That's the latest release on GitHub. Checked 2026-12-23 14:05."
        );

        let available = update_check_text(&update_info(true), "v0.2.2");
        assert_eq!(available.0, "Update available: v0.2.3");
        assert_eq!(available.1, "You're on v0.2.2. Checked 2026-12-23 14:05.");

        // An empty current falls back to the pane's version, and a missing tag reads unknown.
        let bare = UpdateInfo {
            latest: String::new(),
            pending: true,
            current: String::new(),
            has_update: false,
            release_url: String::new(),
            checked_at: String::new(),
        };
        let bare_text = update_check_text(&bare, "v0.2.2");
        assert_eq!(bare_text.0, "Update unknown is still being published");
        assert!(!bare_text.1.contains("Checked"));
    }

    #[test]
    fn install_status_is_absent_until_there_is_something_to_report() {
        let mut state = updates_state(Some(Ok(update_info(true))));
        assert!(install_status(&state).is_none(), "no request yet");
        state.updates.installing = true;
        assert!(install_status(&state).is_some());
    }

    #[test]
    fn install_labels_match_the_platform() {
        if cfg!(windows) {
            assert_eq!(install_button_label(), "Install update");
            assert_eq!(
                install_progress_text(),
                "Downloading and starting the installer… Pushnote will restart."
            );
        } else {
            assert_eq!(install_button_label(), "Download update");
            assert_eq!(install_progress_text(), "Downloading the update package…");
        }
    }
}
