//! The settings draft: every editable field as form state, the checks that mirror the daemon's
//! own validation, and the full config object `config.set` expects.
//!
//! The loaded config is the base: `build_config` clones it and overwrites only the fields the
//! form owns, so anything this window doesn't know about (new sections, extra sink blocks, extra
//! keys) is sent back untouched and with its original JSON types.

use rune::TextEdit;
use serde_json::{json, Map, Value};

use crate::model::{Meta, NamedId};

/// Fields that can carry a validation message (and get the error border).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Field {
    SpeechThreshold,
    SilenceHold,
    MaxSeconds,
    StartupSkip,
    SttModel,
    SttLanguage,
    PreviewTimeout,
    OutboxPoll,
    OutboxBackoff,
    MarkdownDir,
    NotecraftNotebook,
    NotecraftSection,
    NotecraftPageFormat,
    AnchorBaseUrl,
    AnchorTokenFile,
    AnchorTimeout,
}

/// A sink row in the "Notes apps" pane.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EnabledSink {
    pub id: String,
    pub label: String,
    pub enabled: bool,
}

pub const PAGE_FORMATS: [(&str, &str); 3] = [
    ("cmgfm", "CMGFM"),
    ("html", "HTML"),
    ("", "Notebook default"),
];

/// Everything the settings form edits.
pub struct Draft {
    /// Default notes app (sink id).
    pub sink: String,
    /// Every known sink, in display order, with its enabled flag.
    pub enabled: Vec<EnabledSink>,

    // Notes apps
    pub markdown_dir: TextEdit,
    pub notecraft_notebook: TextEdit,
    pub notecraft_section: TextEdit,
    pub notecraft_notebooks: TextEdit,
    pub notecraft_page_format: String,
    pub anchor_base_url: TextEdit,
    pub anchor_token_file: TextEdit,
    pub anchor_tag: TextEdit,
    pub anchor_timeout_s: TextEdit,

    // Audio
    pub audio_source: TextEdit,
    pub speech_threshold: TextEdit,
    pub silence_hold_ms: TextEdit,
    pub max_seconds: TextEdit,
    pub startup_skip_s: TextEdit,
    pub keep_audio: bool,

    // Speech to text
    pub stt_model: TextEdit,
    pub stt_device: String,
    pub stt_compute_type: String,
    pub stt_language: TextEdit,

    // Preview & outbox
    pub preview_mode: String,
    pub overlay_bin: TextEdit,
    pub preview_timeout_s: TextEdit,
    pub outbox_poll_seconds: TextEdit,
    pub backoff_s: TextEdit,
}

impl Default for Draft {
    fn default() -> Self {
        let edit = |text: &str| TextEdit::new(text);
        Self {
            sink: String::new(),
            enabled: Vec::new(),
            markdown_dir: edit(""),
            notecraft_notebook: edit(""),
            notecraft_section: edit(""),
            notecraft_notebooks: edit(""),
            notecraft_page_format: String::new(),
            anchor_base_url: edit(""),
            anchor_token_file: edit(""),
            anchor_tag: edit(""),
            anchor_timeout_s: edit(""),
            audio_source: edit(""),
            speech_threshold: edit(""),
            silence_hold_ms: edit(""),
            max_seconds: edit(""),
            startup_skip_s: edit(""),
            keep_audio: false,
            stt_model: edit(""),
            stt_device: String::new(),
            stt_compute_type: String::new(),
            stt_language: edit(""),
            preview_mode: String::new(),
            overlay_bin: edit(""),
            preview_timeout_s: edit(""),
            outbox_poll_seconds: edit(""),
            backoff_s: edit(""),
        }
    }
}

/// The built-in sinks, used when the daemon's metadata doesn't list any.
pub fn builtin_sinks() -> Vec<NamedId> {
    vec![
        NamedId {
            id: "notecraft".into(),
            label: "Notecraft".into(),
        },
        NamedId {
            id: "anchor".into(),
            label: "Anchor".into(),
        },
        NamedId {
            id: "markdown".into(),
            label: "Markdown".into(),
        },
    ]
}

/// The sink choices to show: the daemon's list, else the built-in three.
pub fn sink_choices(meta: &Meta) -> Vec<NamedId> {
    if meta.sinks.is_empty() {
        builtin_sinks()
    } else {
        meta.sinks.clone()
    }
}

impl Draft {
    /// Fill the form from a full config object and the daemon's metadata.
    pub fn from_config(config: &Value, meta: &Meta) -> Self {
        let sink = str_at(config, &["sink"])
            .unwrap_or_default()
            .trim()
            .to_owned();
        let listed: Vec<String> = at(config, &["enabled_sinks"])
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| item.as_str().map(str::trim))
                    .filter(|item| !item.is_empty())
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default();

        let mut enabled: Vec<EnabledSink> = sink_choices(meta)
            .into_iter()
            .map(|named| EnabledSink {
                enabled: listed.contains(&named.id) || named.id == sink,
                id: named.id,
                label: named.label,
            })
            .collect();
        for id in &listed {
            if !enabled.iter().any(|row| &row.id == id) {
                enabled.push(EnabledSink {
                    id: id.clone(),
                    label: id.clone(),
                    enabled: true,
                });
            }
        }
        if !sink.is_empty() && !enabled.iter().any(|row| row.id == sink) {
            enabled.push(EnabledSink {
                id: sink.clone(),
                label: sink.clone(),
                enabled: true,
            });
        }

        let page_format =
            str_at(config, &["sinks", "notecraft", "page_format"]).unwrap_or_default();
        let page_format = match page_format.trim() {
            "cmgfm" => "cmgfm",
            "html" => "html",
            "md" => "cmgfm",
            _ => "",
        };
        let device = str_at(config, &["stt", "device"]).unwrap_or_else(|| "cuda".into());
        let compute_type =
            str_at(config, &["stt", "compute_type"]).unwrap_or_else(|| "float16".into());
        let preview_mode = str_at(config, &["preview", "mode"]).unwrap_or_else(|| "overlay".into());

        Self {
            sink,
            enabled,
            markdown_dir: edit(
                str_at(config, &["sinks", "markdown", "dir"])
                    .unwrap_or_else(|| "~/notes/daily".into()),
            ),
            notecraft_notebook: edit(
                str_at(config, &["sinks", "notecraft", "notebook"])
                    .unwrap_or_else(|| "Pushnote".into()),
            ),
            notecraft_section: edit(
                str_at(config, &["sinks", "notecraft", "section"])
                    .unwrap_or_else(|| "Daily".into()),
            ),
            notecraft_notebooks: edit(
                str_at(config, &["sinks", "notecraft", "notebooks"]).unwrap_or_default(),
            ),
            notecraft_page_format: page_format.to_owned(),
            anchor_base_url: edit(
                str_at(config, &["sinks", "anchor", "base_url"]).unwrap_or_default(),
            ),
            anchor_token_file: edit(
                str_at(config, &["sinks", "anchor", "token_file"]).unwrap_or_default(),
            ),
            anchor_tag: edit(str_at(config, &["sinks", "anchor", "tag"]).unwrap_or_default()),
            anchor_timeout_s: edit(
                num_at(config, &["sinks", "anchor", "timeout_s"]).unwrap_or_else(|| "10".into()),
            ),
            audio_source: edit(str_at(config, &["audio", "source"]).unwrap_or_default()),
            speech_threshold: edit(
                num_at(config, &["audio", "speech_threshold"]).unwrap_or_else(|| "350".into()),
            ),
            silence_hold_ms: edit(
                num_at(config, &["audio", "silence_hold_ms"]).unwrap_or_else(|| "1500".into()),
            ),
            max_seconds: edit(
                num_at(config, &["audio", "max_seconds"]).unwrap_or_else(|| "300".into()),
            ),
            startup_skip_s: edit(
                num_at(config, &["audio", "startup_skip_s"]).unwrap_or_else(|| "0.6".into()),
            ),
            keep_audio: bool_at(config, &["audio", "keep_audio"]).unwrap_or(false),
            stt_model: edit(
                str_at(config, &["stt", "model"]).unwrap_or_else(|| "large-v3-turbo".into()),
            ),
            stt_device: device.trim().to_owned(),
            stt_compute_type: compute_type.trim().to_owned(),
            stt_language: edit(str_at(config, &["stt", "language"]).unwrap_or_else(|| "en".into())),
            preview_mode: preview_mode.trim().to_owned(),
            overlay_bin: edit(str_at(config, &["preview", "overlay_bin"]).unwrap_or_default()),
            preview_timeout_s: edit(
                num_at(config, &["preview", "timeout_s"]).unwrap_or_else(|| "30.0".into()),
            ),
            outbox_poll_seconds: edit(
                num_at(config, &["outbox", "poll_seconds"]).unwrap_or_else(|| "2.0".into()),
            ),
            backoff_s: edit(
                backoff_at(config, &["outbox", "backoff_s"])
                    .unwrap_or_else(|| "5, 15, 60, 300, 900, 3600".into()),
            ),
        }
    }

    /// Every editable value as plain strings, in a fixed order, for the "unsaved changes" check.
    pub fn snapshot(&self) -> Vec<String> {
        let mut out: Vec<String> = vec![self.sink.clone()];
        for row in &self.enabled {
            out.push(format!("{}={}", row.id, u8::from(row.enabled)));
        }
        out.extend([
            self.markdown_dir.text.clone(),
            self.notecraft_notebook.text.clone(),
            self.notecraft_section.text.clone(),
            self.notecraft_notebooks.text.clone(),
            self.notecraft_page_format.clone(),
            self.anchor_base_url.text.clone(),
            self.anchor_token_file.text.clone(),
            self.anchor_tag.text.clone(),
            self.anchor_timeout_s.text.clone(),
            self.audio_source.text.clone(),
            self.speech_threshold.text.clone(),
            self.silence_hold_ms.text.clone(),
            self.max_seconds.text.clone(),
            self.startup_skip_s.text.clone(),
            u8::from(self.keep_audio).to_string(),
            self.stt_model.text.clone(),
            self.stt_device.clone(),
            self.stt_compute_type.clone(),
            self.stt_language.text.clone(),
            self.preview_mode.clone(),
            self.overlay_bin.text.clone(),
            self.preview_timeout_s.text.clone(),
            self.outbox_poll_seconds.text.clone(),
            self.backoff_s.text.clone(),
        ]);
        out
    }

    pub fn is_enabled(&self, sink: &str) -> bool {
        self.enabled.iter().any(|row| row.id == sink && row.enabled)
    }

    pub fn set_enabled(&mut self, sink: &str, on: bool) {
        // The default app always stays enabled; it is enforced here as well as in the view.
        if !on && self.sink == sink {
            return;
        }
        if let Some(row) = self.enabled.iter_mut().find(|row| row.id == sink) {
            row.enabled = on;
        }
    }

    /// Make `sink` the default, turning it on if it was off.
    pub fn choose_default(&mut self, sink: &str) {
        self.sink = sink.to_owned();
        if let Some(row) = self.enabled.iter_mut().find(|row| row.id == sink) {
            row.enabled = true;
        } else {
            self.enabled.push(EnabledSink {
                id: sink.to_owned(),
                label: sink.to_owned(),
                enabled: true,
            });
        }
    }

    /// Build the full config object from `base` plus the form. Returns every field error when
    /// anything doesn't parse.
    pub fn build_config(&self, base: &Value) -> Result<Value, Vec<(Field, String)>> {
        let mut errors: Vec<(Field, String)> = Vec::new();
        let mut root = base.as_object().cloned().unwrap_or_default();

        // --- sink + enabled_sinks
        let sink = self.sink.trim().to_owned();
        let mut enabled: Vec<String> = self
            .enabled
            .iter()
            .filter(|row| row.enabled)
            .map(|row| row.id.clone())
            .collect();
        if !sink.is_empty() && !enabled.contains(&sink) {
            enabled.push(sink.clone());
        }
        root.insert("sink".into(), json!(sink));
        root.insert("enabled_sinks".into(), json!(enabled));

        // --- audio
        let mut audio = section_object(&root, "audio");
        audio.insert("source".into(), json!(self.audio_source.text.trim()));
        if let Some(v) = int_field(
            &mut errors,
            Field::SpeechThreshold,
            &self.speech_threshold.text,
            0,
            "Enter a whole number, 0 or more.",
        ) {
            audio.insert("speech_threshold".into(), json!(v));
        }
        if let Some(v) = int_field(
            &mut errors,
            Field::SilenceHold,
            &self.silence_hold_ms.text,
            0,
            "Enter a whole number of milliseconds, 0 or more.",
        ) {
            audio.insert("silence_hold_ms".into(), json!(v));
        }
        if let Some(v) = int_field(
            &mut errors,
            Field::MaxSeconds,
            &self.max_seconds.text,
            1,
            "Enter a whole number of seconds, 1 or more.",
        ) {
            audio.insert("max_seconds".into(), json!(v));
        }
        audio.insert("keep_audio".into(), json!(self.keep_audio));
        if let Some(v) = float_field(
            &mut errors,
            Field::StartupSkip,
            &self.startup_skip_s.text,
            Some(0.0),
            None,
            "Enter a number of seconds, 0 or more.",
        ) {
            audio.insert("startup_skip_s".into(), json!(v));
        }
        root.insert("audio".into(), Value::Object(audio));

        // --- stt
        let mut stt = section_object(&root, "stt");
        let model = self.stt_model.text.trim().to_owned();
        if model.is_empty() {
            errors.push((Field::SttModel, "Enter a model name.".into()));
        } else {
            stt.insert("model".into(), json!(model));
        }
        let device = if self.stt_device.trim().is_empty() {
            "cuda".to_owned()
        } else {
            self.stt_device.trim().to_owned()
        };
        stt.insert("device".into(), json!(device));
        let compute_type = if self.stt_compute_type.trim().is_empty() {
            "float16".to_owned()
        } else {
            self.stt_compute_type.trim().to_owned()
        };
        stt.insert("compute_type".into(), json!(compute_type));
        let language = self.stt_language.text.trim().to_owned();
        if !valid_language(&language) {
            errors.push((
                Field::SttLanguage,
                "Use a language code such as en or pt-BR.".into(),
            ));
        } else {
            stt.insert("language".into(), json!(language));
        }
        root.insert("stt".into(), Value::Object(stt));

        // --- preview
        let mut preview = section_object(&root, "preview");
        let mode = if self.preview_mode.trim().is_empty() {
            "overlay".to_owned()
        } else {
            self.preview_mode.trim().to_owned()
        };
        preview.insert("mode".into(), json!(mode));
        if let Some(v) = float_field(
            &mut errors,
            Field::PreviewTimeout,
            &self.preview_timeout_s.text,
            Some(0.0),
            None,
            "Enter a number of seconds, 0 or more.",
        ) {
            preview.insert("timeout_s".into(), json!(v));
        }
        preview.insert("overlay_bin".into(), json!(self.overlay_bin.text.trim()));
        root.insert("preview".into(), Value::Object(preview));

        // --- outbox
        let mut outbox = section_object(&root, "outbox");
        if let Some(v) = float_field(
            &mut errors,
            Field::OutboxPoll,
            &self.outbox_poll_seconds.text,
            None,
            Some(0.0),
            "Enter a number of seconds greater than 0.",
        ) {
            outbox.insert("poll_seconds".into(), json!(v));
        }
        match parse_backoff(&self.backoff_s.text) {
            Ok(values) => {
                outbox.insert("backoff_s".into(), Value::Array(values));
            }
            Err(()) => errors.push((
                Field::OutboxBackoff,
                "Enter seconds separated by commas, like 5, 15, 60.".into(),
            )),
        }
        root.insert("outbox".into(), Value::Object(outbox));

        // --- sinks
        let mut sinks = section_object(&root, "sinks");

        let mut markdown = section_object(&sinks, "markdown");
        let dir = self.markdown_dir.text.trim().to_owned();
        if dir.is_empty() {
            errors.push((
                Field::MarkdownDir,
                "Enter a folder for the daily notes.".into(),
            ));
        } else {
            markdown.insert("dir".into(), json!(dir));
        }
        sinks.insert("markdown".into(), Value::Object(markdown));

        let mut notecraft = section_object(&sinks, "notecraft");
        let notebook = self.notecraft_notebook.text.trim().to_owned();
        if notebook.is_empty() {
            errors.push((
                Field::NotecraftNotebook,
                "Enter the notebook to file notes in.".into(),
            ));
        } else {
            notecraft.insert("notebook".into(), json!(notebook));
        }
        let section = self.notecraft_section.text.trim().to_owned();
        if section.is_empty() {
            errors.push((
                Field::NotecraftSection,
                "Enter the section to file notes in.".into(),
            ));
        } else {
            notecraft.insert("section".into(), json!(section));
        }
        notecraft.insert(
            "notebooks".into(),
            json!(self.notecraft_notebooks.text.trim()),
        );
        let page_format = match self.notecraft_page_format.trim() {
            "cmgfm" => "cmgfm",
            "html" => "html",
            "" => "",
            _ => {
                errors.push((
                    Field::NotecraftPageFormat,
                    "Choose CMGFM, HTML, or the notebook default.".into(),
                ));
                "cmgfm"
            }
        };
        notecraft.insert("page_format".into(), json!(page_format));
        sinks.insert("notecraft".into(), Value::Object(notecraft));

        let mut anchor = section_object(&sinks, "anchor");
        let base_url = self
            .anchor_base_url
            .text
            .trim()
            .trim_end_matches('/')
            .to_owned();
        if !valid_http_url(&base_url) {
            errors.push((
                Field::AnchorBaseUrl,
                "Enter an http:// or https:// address.".into(),
            ));
        } else {
            anchor.insert("base_url".into(), json!(base_url));
        }
        let token_file = self.anchor_token_file.text.trim().to_owned();
        if token_file.is_empty() {
            errors.push((
                Field::AnchorTokenFile,
                "Enter the path to the file holding your Anchor token.".into(),
            ));
        } else {
            anchor.insert("token_file".into(), json!(token_file));
        }
        anchor.insert("tag".into(), json!(self.anchor_tag.text.trim()));
        if let Some(v) = float_field(
            &mut errors,
            Field::AnchorTimeout,
            &self.anchor_timeout_s.text,
            None,
            Some(0.0),
            "Enter a number of seconds greater than 0.",
        ) {
            anchor.insert("timeout_s".into(), json!(v));
        }
        sinks.insert("anchor".into(), Value::Object(anchor));

        root.insert("sinks".into(), Value::Object(sinks));

        if errors.is_empty() {
            Ok(Value::Object(root))
        } else {
            Err(errors)
        }
    }
}

fn edit(text: String) -> TextEdit {
    TextEdit::new(text)
}

fn at<'a>(value: &'a Value, path: &[&str]) -> Option<&'a Value> {
    let mut current = value;
    for key in path {
        current = current.get(key)?;
    }
    Some(current)
}

fn str_at(value: &Value, path: &[&str]) -> Option<String> {
    at(value, path).and_then(Value::as_str).map(str::to_owned)
}

fn num_at(value: &Value, path: &[&str]) -> Option<String> {
    match at(value, path) {
        Some(Value::Number(number)) => Some(number.to_string()),
        _ => None,
    }
}

fn bool_at(value: &Value, path: &[&str]) -> Option<bool> {
    at(value, path).and_then(Value::as_bool)
}

fn backoff_at(value: &Value, path: &[&str]) -> Option<String> {
    let items = at(value, path)?.as_array()?;
    let parts: Vec<String> = items
        .iter()
        .filter_map(|item| match item {
            Value::Number(number) => Some(number.to_string()),
            _ => None,
        })
        .collect();
    if parts.is_empty() {
        None
    } else {
        Some(parts.join(", "))
    }
}

/// The object at `key` on `parent`, cloned so unknown keys survive, or a fresh one.
fn section_object(parent: &Map<String, Value>, key: &str) -> Map<String, Value> {
    parent
        .get(key)
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

fn int_field(
    errors: &mut Vec<(Field, String)>,
    field: Field,
    raw: &str,
    min: i64,
    message: &str,
) -> Option<i64> {
    match raw.trim().parse::<i64>() {
        Ok(number) if number >= min => Some(number),
        _ => {
            errors.push((field, message.to_owned()));
            None
        }
    }
}

fn float_field(
    errors: &mut Vec<(Field, String)>,
    field: Field,
    raw: &str,
    min: Option<f64>,
    exclusive_min: Option<f64>,
    message: &str,
) -> Option<f64> {
    let parsed = raw
        .trim()
        .parse::<f64>()
        .ok()
        .filter(|number| number.is_finite());
    match parsed {
        Some(number)
            if min.is_none_or(|min| number >= min)
                && exclusive_min.is_none_or(|min| number > min) =>
        {
            Some(number)
        }
        _ => {
            errors.push((field, message.to_owned()));
            None
        }
    }
}

/// "5, 15, 60" → `[5, 15, 60]`: commas or spaces separate; whole numbers stay integers.
fn parse_backoff(raw: &str) -> Result<Vec<Value>, ()> {
    let mut values = Vec::new();
    for part in raw
        .split([',', ' ', '\t', '\n'])
        .map(str::trim)
        .filter(|part| !part.is_empty())
    {
        if let Ok(whole) = part.parse::<i64>() {
            if whole < 0 {
                return Err(());
            }
            values.push(json!(whole));
            continue;
        }
        match part.parse::<f64>() {
            Ok(number) if number.is_finite() && number >= 0.0 => values.push(json!(number)),
            _ => return Err(()),
        }
    }
    if values.is_empty() {
        Err(())
    } else {
        Ok(values)
    }
}

fn valid_language(text: &str) -> bool {
    let mut parts = text.split(['-', '_']);
    let Some(first) = parts.next() else {
        return false;
    };
    if !(2..=8).contains(&first.len()) || !first.bytes().all(|b| b.is_ascii_alphabetic()) {
        return false;
    }
    parts.all(|part| {
        (2..=8).contains(&part.len()) && part.bytes().all(|b| b.is_ascii_alphanumeric())
    })
}

fn valid_http_url(text: &str) -> bool {
    let rest = text
        .strip_prefix("http://")
        .or_else(|| text.strip_prefix("https://"));
    let Some(rest) = rest else {
        return false;
    };
    let host = rest.split('/').next().unwrap_or("");
    !host.is_empty()
        && !host.chars().any(char::is_whitespace)
        && !text.chars().any(char::is_whitespace)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Meta;
    use serde_json::json;

    pub fn sample_meta() -> Meta {
        Meta::from_value(&json!({
            "version": "0.1.0",
            "config_path": "/home/me/.config/pushnote/config.toml",
            "sinks": [{"id": "notecraft", "label": "Notecraft"}, {"id": "anchor", "label": "Anchor"}, {"id": "markdown", "label": "Markdown"}],
            "audio_sources": [{"id": "alsa_input.usb-x", "label": "USB Mic Mono"}],
            "stt_models": ["large-v3-turbo", "small"],
            "stt_devices": ["cuda", "cpu"],
            "stt_compute_types": ["float16", "int8"],
            "preview_modes": ["overlay", "auto", "kdialog", "none"]
        }))
    }

    pub fn sample_config() -> Value {
        json!({
            "sink": "notecraft",
            "enabled_sinks": ["notecraft", "anchor", "markdown"],
            "audio": {"source": "alsa_input.usb-x", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "startup_skip_s": 0.6},
            "stt": {"model": "large-v3-turbo", "device": "cuda", "compute_type": "float16", "language": "en"},
            "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
            "outbox": {"poll_seconds": 2.0, "backoff_s": [5, 15, 60, 300, 900, 3600]},
            "sinks": {
                "markdown": {"dir": "~/notes/daily"},
                "notecraft": {"notebook": "Pushnote", "section": "Daily", "notebooks": "", "page_format": "cmgfm"},
                "anchor": {"base_url": "http://localhost:3240", "token_file": "~/.config/pushnote/anchor.token", "tag": "voice", "timeout_s": 10.0}
            },
            "future_section": {"kept": true}
        })
    }

    #[test]
    fn round_trips_a_config_unchanged_with_original_types() {
        let meta = sample_meta();
        let config = sample_config();
        let draft = Draft::from_config(&config, &meta);
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(
            built, config,
            "unchanged draft rebuilds the same config, types and unknown keys included"
        );
        assert!(built["audio"]["speech_threshold"].is_i64());
        assert!(
            built["preview"]["timeout_s"].is_f64() || built["preview"]["timeout_s"].is_number()
        );
        assert_eq!(
            built["outbox"]["backoff_s"],
            json!([5, 15, 60, 300, 900, 3600])
        );
    }

    #[test]
    fn edits_land_in_the_right_places() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.choose_default("markdown");
        draft.set_enabled("anchor", false);
        draft.set_enabled("notecraft", false);
        draft.markdown_dir.replace_text("~/journal");
        draft.silence_hold_ms.replace_text("900");
        draft.keep_audio = true;
        draft.startup_skip_s.replace_text("0.25");
        draft.notecraft_page_format = String::new();
        draft.anchor_base_url.replace_text("https://anchor.example");
        draft.anchor_timeout_s.replace_text("4.5");
        draft.preview_mode = "none".into();
        draft.preview_timeout_s.replace_text("0");
        draft.backoff_s.replace_text("1.5, 10,60");
        draft.stt_device = "cpu".into();
        draft.stt_language.replace_text("pt-BR");
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["sink"], "markdown");
        assert_eq!(built["enabled_sinks"], json!(["markdown"]));
        assert_eq!(built["sinks"]["markdown"]["dir"], "~/journal");
        assert_eq!(built["audio"]["silence_hold_ms"], 900);
        assert_eq!(built["audio"]["keep_audio"], true);
        assert_eq!(built["audio"]["startup_skip_s"], 0.25);
        assert_eq!(built["sinks"]["notecraft"]["page_format"], "");
        assert_eq!(
            built["sinks"]["anchor"]["base_url"],
            "https://anchor.example"
        );
        assert_eq!(built["sinks"]["anchor"]["timeout_s"], 4.5);
        assert_eq!(built["preview"]["mode"], "none");
        assert_eq!(built["preview"]["timeout_s"], 0.0);
        assert_eq!(built["outbox"]["backoff_s"], json!([1.5, 10, 60]));
        assert_eq!(built["stt"]["device"], "cpu");
        assert_eq!(built["stt"]["language"], "pt-BR");
        assert_eq!(
            built["future_section"],
            json!({"kept": true}),
            "unknown sections survive"
        );
    }

    #[test]
    fn the_default_sink_cannot_be_switched_off() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.set_enabled("notecraft", false);
        assert!(draft.is_enabled("notecraft"));
        draft.choose_default("anchor");
        draft.set_enabled("notecraft", false);
        assert!(!draft.is_enabled("notecraft"));
        assert!(draft.is_enabled("anchor"));
        // Choosing a disabled app as default turns it on.
        draft.set_enabled("anchor", false);
        draft.choose_default("anchor");
        assert!(draft.is_enabled("anchor"));
    }

    #[test]
    fn disabled_default_in_the_loaded_config_is_kept_usable() {
        let meta = sample_meta();
        let mut config = sample_config();
        config["sink"] = json!("anchor");
        config["enabled_sinks"] = json!(["markdown"]);
        let draft = Draft::from_config(&config, &meta);
        assert!(
            draft.is_enabled("anchor"),
            "the default is always enabled in the form"
        );
        assert!(draft.is_enabled("markdown"));
        assert!(!draft.is_enabled("notecraft"));
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["enabled_sinks"], json!(["anchor", "markdown"]));
    }

    #[test]
    fn validation_names_every_bad_field() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.speech_threshold.replace_text("-1");
        draft.silence_hold_ms.replace_text("1.5");
        draft.max_seconds.replace_text("0");
        draft.startup_skip_s.replace_text("abc");
        draft.stt_model.replace_text("   ");
        draft.stt_language.replace_text("english language");
        draft.preview_timeout_s.replace_text("-2");
        draft.outbox_poll_seconds.replace_text("0");
        draft.backoff_s.replace_text("5, soon");
        draft.markdown_dir.replace_text(" ");
        draft.notecraft_notebook.replace_text("");
        draft.notecraft_section.replace_text("");
        draft.anchor_base_url.replace_text("localhost:3240");
        draft.anchor_token_file.replace_text("");
        draft.anchor_timeout_s.replace_text("0");
        let errors = draft.build_config(&config).unwrap_err();
        let fields: Vec<Field> = errors.iter().map(|(field, _)| *field).collect();
        for expected in [
            Field::SpeechThreshold,
            Field::SilenceHold,
            Field::MaxSeconds,
            Field::StartupSkip,
            Field::SttModel,
            Field::SttLanguage,
            Field::PreviewTimeout,
            Field::OutboxPoll,
            Field::OutboxBackoff,
            Field::MarkdownDir,
            Field::NotecraftNotebook,
            Field::NotecraftSection,
            Field::AnchorBaseUrl,
            Field::AnchorTokenFile,
            Field::AnchorTimeout,
        ] {
            assert!(
                fields.contains(&expected),
                "missing error for {expected:?}: {errors:?}"
            );
        }
        assert_eq!(errors.len(), 15);
    }

    #[test]
    fn backoff_and_url_parsing() {
        assert_eq!(
            parse_backoff("5, 15, 60"),
            Ok(vec![json!(5), json!(15), json!(60)])
        );
        assert_eq!(parse_backoff(" 2.5  4 "), Ok(vec![json!(2.5), json!(4)]));
        assert!(parse_backoff("").is_err());
        assert!(parse_backoff("5, x").is_err());
        assert!(parse_backoff("5, -1").is_err());
        assert!(valid_http_url("http://localhost:3240"));
        assert!(valid_http_url("https://notes.example/path"));
        assert!(!valid_http_url("notes.example"));
        assert!(!valid_http_url("http://"));
        assert!(!valid_http_url("http://a b"));
        assert!(valid_language("en"));
        assert!(valid_language("pt-BR"));
        assert!(valid_language("zh_Hans"));
        assert!(!valid_language("e"));
        assert!(!valid_language("en us"));
        assert!(!valid_language(""));
    }

    #[test]
    fn snapshot_tracks_edits_and_unknown_sinks_are_preserved() {
        let meta = sample_meta();
        let mut config = sample_config();
        config["enabled_sinks"] = json!(["notecraft", "custom"]);
        config["sinks"]["custom"] = json!({"x": 1});
        let mut draft = Draft::from_config(&config, &meta);
        let before = draft.snapshot();
        assert_eq!(before, Draft::from_config(&config, &meta).snapshot());
        assert!(draft
            .enabled
            .iter()
            .any(|row| row.id == "custom" && row.enabled));
        draft.anchor_tag.replace_text("changed");
        assert_ne!(before, draft.snapshot());
        let built = draft.build_config(&config).unwrap();
        assert_eq!(built["enabled_sinks"], json!(["notecraft", "custom"]));
        assert_eq!(built["sinks"]["custom"], json!({"x": 1}));
    }
}
