//! The four settings panes: Notes apps, Audio, Speech to text, Preview & outbox. Each is a
//! column of cards built from `widgets` and driven by `State`'s draft.

use rune::{col, edit_access, el, row, text, El, TextEdit};

use crate::config_model::{EnabledSink, Field, PAGE_FORMATS};
use crate::state::Pane;
use crate::theme as t;
use crate::widgets::{
    card, dim, pills, row_block, row_two, section, switch, text_field, Choice, FieldOpts,
};
use crate::State;

pub fn pane(s: &State) -> El {
    match s.pane {
        Pane::Apps => apps(s),
        Pane::Audio => audio(s),
        Pane::Stt => stt(s),
        Pane::Preview => preview(s),
    }
}

fn pane_col(key: &'static str, sections: Vec<El>) -> El {
    col().key(key).w_full().gap(18.0).children(sections)
}

fn section_with_note(key: &'static str, title: &str, note: &str, body: El) -> El {
    col()
        .key(key)
        .w_full()
        .gap(7.0)
        .child(
            col()
                .gap(3.0)
                .ml(12.0)
                .child(
                    text(title.to_uppercase())
                        .font(t::SECTION)
                        .color(t::ink_muted()),
                )
                .child(
                    text(note.to_owned())
                        .font(t::DESC)
                        .color(t::ink_faint())
                        .wrap(),
                ),
        )
        .child(body)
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
            el().h(32.0)
                .items_center()
                .child(text(unit).font(t::UNIT).color(t::ink_muted())),
        );
    }
    dim(row_two(row_key, title, desc, error, control), dimmed)
}

// ---------------------------------------------------------------- Notes apps

fn badge(text_value: &'static str) -> El {
    el().key("badge")
        .h(20.0)
        .px(7.0)
        .radius(6.0)
        .center()
        .fill(t::chosen_fill())
        .border(1.0, t::chosen_edge())
        .child(text(text_value).font(t::BADGE).color(t::amber()))
}

fn apps(s: &State) -> El {
    let choices: Vec<Choice> = s
        .draft
        .enabled
        .iter()
        .map(|row| Choice::new(row.id.clone(), row.label.clone()))
        .collect();
    let picker = pills("default-sink", choices, &s.draft.sink, false, |s, id| {
        s.choose_default(id)
    });
    let default_card = section(
        "default-section",
        "Default notes app",
        vec![row_block(
            "default-row",
            "New notes go to",
            Some("Every note is filed here unless you pick another app in the preview. The default app always stays enabled."),
            picker,
        )],
    );

    let cards: Vec<El> = s
        .draft
        .enabled
        .iter()
        .map(|row| sink_card(s, row))
        .collect();
    let apps_section = section_with_note(
        "apps-section",
        "Notes apps",
        "Apps that are on show up in the preview's destination picker.",
        col().key("sink-cards").w_full().gap(10.0).children(cards),
    );

    pane_col("pane-apps", vec![default_card, apps_section])
}

fn sink_card(s: &State, sink: &EnabledSink) -> El {
    let id = sink.id.as_str();
    let is_default = s.draft.sink == id;
    let enabled = sink.enabled;
    let dimmed = !enabled;

    let mut heading = row()
        .items_center()
        .gap(8.0)
        .child(text(sink.label.clone()).font(t::SINK_TITLE).color(t::ink()));
    if is_default {
        heading = heading.child(badge("Default"));
    }
    let mut left = col().grow(1.0).min_w(0.0).gap(2.0).child(heading);
    if is_default {
        left = left.child(
            text("The default app — kept on.".to_owned())
                .font(t::DESC)
                .color(t::ink_muted()),
        );
    }
    let toggle_sink = sink.id.clone();
    let toggle_label = if is_default {
        format!("{} is the default app and always enabled", sink.label)
    } else {
        format!("Enable {}", sink.label)
    };
    let toggle = switch(
        format!("toggle-sink-{id}"),
        toggle_label,
        enabled,
        is_default,
        move |s, _tx| {
            let next = !s.draft.is_enabled(&toggle_sink);
            s.set_sink_enabled(&toggle_sink, next);
        },
    );
    let header = row()
        .key("sink-header")
        .w_full()
        .min_h(54.0)
        .px(12.0)
        .py(9.0)
        .items_center()
        .gap(18.0)
        .child(left)
        .child(toggle);

    let mut rows: Vec<El> = vec![header];
    match id {
        "markdown" => rows.push(field_row(
            s,
            "row-markdown-dir",
            "Daily notes folder",
            Some("Notes are appended to a YYYY-MM-DD.md file in this folder."),
            Some(Field::MarkdownDir),
            FieldOpts::new(260.0).mono().placeholder("~/notes/daily"),
            dimmed,
            &s.draft.markdown_dir,
            edit_access(|s: &mut State| &mut s.draft.markdown_dir),
        )),
        "notecraft" => {
            rows.push(field_row(
                s,
                "row-notecraft-notebook",
                "Notebook",
                None,
                Some(Field::NotecraftNotebook),
                FieldOpts::new(220.0).placeholder("Pushnote"),
                dimmed,
                &s.draft.notecraft_notebook,
                edit_access(|s: &mut State| &mut s.draft.notecraft_notebook),
            ));
            rows.push(field_row(
                s,
                "row-notecraft-section",
                "Section",
                None,
                Some(Field::NotecraftSection),
                FieldOpts::new(220.0).placeholder("Daily"),
                dimmed,
                &s.draft.notecraft_section,
                edit_access(|s: &mut State| &mut s.draft.notecraft_section),
            ));
            rows.push(field_row(
                s,
                "row-notecraft-notebooks",
                "Notebooks folder",
                Some("Optional folder of local notebooks, when they aren't in the app's usual place."),
                None,
                FieldOpts::new(260.0).mono().placeholder("Uses the app's own"),
                dimmed,
                &s.draft.notecraft_notebooks,
                edit_access(|s: &mut State| &mut s.draft.notecraft_notebooks),
            ));
            let formats: Vec<Choice> = PAGE_FORMATS
                .iter()
                .map(|(value, label)| Choice::new(*value, *label))
                .collect();
            let format_picker = pills(
                "page-format",
                formats,
                &s.draft.notecraft_page_format,
                dimmed,
                |s, id| {
                    s.draft.notecraft_page_format = id.to_owned();
                    s.edited();
                },
            );
            rows.push(dim(
                row_two(
                    "row-notecraft-page-format",
                    "Page format",
                    Some("Format for the daily page Notecraft creates."),
                    None,
                    format_picker,
                ),
                dimmed,
            ));
        }
        "anchor" => {
            rows.push(field_row(
                s,
                "row-anchor-base-url",
                "Server URL",
                Some("Address of your Anchor server."),
                Some(Field::AnchorBaseUrl),
                FieldOpts::new(260.0)
                    .mono()
                    .placeholder("http://localhost:3240"),
                dimmed,
                &s.draft.anchor_base_url,
                edit_access(|s: &mut State| &mut s.draft.anchor_base_url),
            ));
            rows.push(field_row(
                s,
                "row-anchor-token-file",
                "Token file",
                Some("File holding your Anchor API token."),
                Some(Field::AnchorTokenFile),
                FieldOpts::new(260.0)
                    .mono()
                    .placeholder("~/.config/pushnote/anchor.token"),
                dimmed,
                &s.draft.anchor_token_file,
                edit_access(|s: &mut State| &mut s.draft.anchor_token_file),
            ));
            rows.push(field_row(
                s,
                "row-anchor-tag",
                "Tag",
                Some("Added to each note (optional)."),
                None,
                FieldOpts::new(140.0).placeholder("voice"),
                dimmed,
                &s.draft.anchor_tag,
                edit_access(|s: &mut State| &mut s.draft.anchor_tag),
            ));
            rows.push(number_row(
                s,
                "row-anchor-timeout",
                "Request timeout",
                None,
                Field::AnchorTimeout,
                92.0,
                Some("s"),
                dimmed,
                &s.draft.anchor_timeout_s,
                edit_access(|s: &mut State| &mut s.draft.anchor_timeout_s),
            ));
        }
        _ => rows.push(
            row().key("sink-blank").w_full().px(12.0).py(10.0).child(
                text("This app has no extra settings here.".to_owned())
                    .font(t::DESC)
                    .color(t::ink_muted()),
            ),
        ),
    }

    col().key(format!("sink-{id}")).w_full().child(card(rows))
}

// ---------------------------------------------------------------- Audio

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
            Some("The PipeWire or ALSA source pushnote records from. Pick a device, or paste its id."),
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
            number_row(
                s,
                "row-speech-threshold",
                "Speech threshold",
                Some("Volume that counts as speech. Lower it if your voice gets cut off."),
                Field::SpeechThreshold,
                92.0,
                None,
                false,
                &s.draft.speech_threshold,
                edit_access(|s: &mut State| &mut s.draft.speech_threshold),
            ),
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

fn stt(s: &State) -> El {
    let model_now = s.draft.stt_model.text.trim().to_owned();
    let mut model_choices = Choice::from_ids(&s.meta.stt_models, str::to_owned);
    if !model_now.is_empty() && !model_choices.iter().any(|choice| choice.id == model_now) {
        model_choices.insert(0, Choice::new(model_now.clone(), model_now.clone()));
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
    let model_block = row_block(
        "row-stt-model",
        "Model",
        Some("The Whisper model the daemon keeps loaded. Larger models are more accurate and take longer to load."),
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

/// Shorten a long id for a pill label.
fn short(raw: &str, max_chars: usize) -> String {
    if raw.chars().count() <= max_chars {
        return raw.to_owned();
    }
    let mut out: String = raw.chars().take(max_chars.saturating_sub(1)).collect();
    out.push('…');
    out
}
