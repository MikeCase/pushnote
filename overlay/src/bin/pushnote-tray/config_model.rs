//! The settings draft: every editable field as form state, the checks that mirror the daemon's
//! own validation, and the full config object `config.set` expects.
//!
//! Notes apps are dynamic: one [`SinkInstance`] per entry of `config.sinks`, in order, whose
//! fields come from `meta.sink_types[type].fields`. The audio, speech-to-text, preview and
//! outbox fields are fixed. The loaded config is the base: `build_config` clones it and
//! overwrites only the fields the form owns, so anything this window doesn't know about (new
//! sections, extra keys, unknown keys inside an app) is sent back untouched and with its
//! original JSON types.

use rune::TextEdit;
use serde_json::{json, Map, Value};

use crate::hotkey;
use crate::model::{FieldKind, FieldOption, FieldSpec, Meta, SinkType};

/// Fixed (non-notes-app) fields that can carry a validation message.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Field {
    SpeechThreshold,
    SilenceHold,
    MaxSeconds,
    StartupSkip,
    KeepDir,
    Hotkey,
    SttModel,
    SttLanguage,
    PreviewTimeout,
    OutboxPoll,
    OutboxBackoff,
}

/// What a validation message belongs to (and what gets the error border).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Problem {
    Fixed(Field),
    /// The name of notes app `id` is empty.
    SinkLabel(String),
    /// Field `key` of notes app `id` failed validation.
    SinkField(String, String),
    /// Something about the notes-apps list as a whole (no apps, default missing or off).
    Sinks,
}

/// The editable half of a notes-app field: what kind of control holds it and its value.
pub enum FieldControl {
    Text(TextEdit),
    Number(TextEdit),
    Bool(bool),
    /// The selected option's value (may be "").
    Choice(String),
}

impl FieldControl {
    pub fn edit_mut(&mut self) -> Option<&mut TextEdit> {
        match self {
            FieldControl::Text(edit) | FieldControl::Number(edit) => Some(edit),
            _ => None,
        }
    }
}

/// One field of a notes-app instance: its schema and its current value.
pub struct SinkField {
    pub spec: FieldSpec,
    pub control: FieldControl,
}

/// One configured notes app: an instance of a `meta.sink_types` type.
pub struct SinkInstance {
    pub id: String,
    /// The type id from `meta.sink_types`.
    pub kind: String,
    pub type_label: String,
    pub type_description: String,
    /// True when the daemon's schema has this type; otherwise its fields can't be shown.
    pub missing_type: bool,
    pub label: TextEdit,
    pub enabled: bool,
    pub fields: Vec<SinkField>,
}

impl SinkInstance {
    /// A brand-new instance of `spec` with the schema's defaults.
    fn from_spec(id: &str, spec: &SinkType) -> Self {
        let fields = spec
            .fields
            .iter()
            .map(|field_spec| SinkField {
                control: control_for(field_spec, &field_spec.default, true),
                spec: field_spec.clone(),
            })
            .collect();
        Self {
            id: id.to_owned(),
            kind: spec.id.clone(),
            type_label: spec.label.clone(),
            type_description: spec.description.clone(),
            missing_type: false,
            label: TextEdit::new(spec.label.clone()),
            enabled: true,
            fields,
        }
    }

    /// An instance from a `config.sinks` entry. `type` defaults to the instance id, a missing
    /// `label` comes from the type, and `enabled` falls back to the caller's guess (the legacy
    /// `enabled_sinks` list, or "it is the default").
    fn from_block(
        id: &str,
        block: &Map<String, Value>,
        types: &[SinkType],
        enabled_default: bool,
    ) -> Self {
        let kind = block
            .get("type")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|kind| !kind.is_empty())
            .unwrap_or(id)
            .to_owned();
        let spec = types.iter().find(|sink_type| sink_type.id == kind);
        let label = block
            .get("label")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|label| !label.is_empty())
            .map(str::to_owned)
            .or_else(|| spec.map(|spec| spec.label.clone()))
            .unwrap_or_else(|| kind.clone());
        let enabled = block
            .get("enabled")
            .and_then(Value::as_bool)
            .unwrap_or(enabled_default);
        let fields = spec
            .map(|spec| {
                spec.fields
                    .iter()
                    .map(|field_spec| {
                        let value = block.get(&field_spec.key).unwrap_or(&field_spec.default);
                        SinkField {
                            spec: field_spec.clone(),
                            control: control_for(field_spec, value, false),
                        }
                    })
                    .collect()
            })
            .unwrap_or_default();
        let (type_label, type_description) = match spec {
            Some(spec) => (spec.label.clone(), spec.description.clone()),
            None => (kind.clone(), String::new()),
        };
        Self {
            id: id.to_owned(),
            kind,
            type_label,
            type_description,
            missing_type: spec.is_none(),
            label: TextEdit::new(label),
            enabled,
            fields,
        }
    }

    pub fn field_mut(&mut self, key: &str) -> Option<&mut SinkField> {
        self.fields.iter_mut().find(|field| field.spec.key == key)
    }
}

/// Everything the settings form edits.
pub struct Draft {
    /// Default notes app: an instance id from `sinks`.
    pub sink: String,
    /// Configured notes apps, in config order.
    pub sinks: Vec<SinkInstance>,

    // Audio
    pub audio_source: TextEdit,
    pub speech_threshold: TextEdit,
    pub silence_hold_ms: TextEdit,
    pub max_seconds: TextEdit,
    pub startup_skip_s: TextEdit,
    pub keep_audio: bool,
    pub keep_dir: TextEdit,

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

    // Hotkey
    /// The toggle accelerator (`""` disables the shortcut).
    pub hotkey_toggle: TextEdit,

    // Updates
    /// Check GitHub Releases on startup and daily (`updates.auto_check`).
    pub updates_auto_check: bool,
}

fn edit(text: impl Into<String>) -> TextEdit {
    TextEdit::new(text)
}

impl Default for Draft {
    fn default() -> Self {
        Self {
            sink: String::new(),
            sinks: Vec::new(),
            audio_source: edit(""),
            speech_threshold: edit(""),
            silence_hold_ms: edit(""),
            max_seconds: edit(""),
            startup_skip_s: edit(""),
            keep_audio: false,
            keep_dir: edit(DEFAULT_KEEP_DIR),
            stt_model: edit(""),
            stt_device: String::new(),
            stt_compute_type: String::new(),
            stt_language: edit(""),
            preview_mode: String::new(),
            overlay_bin: edit(""),
            preview_timeout_s: edit(""),
            outbox_poll_seconds: edit(""),
            backoff_s: edit(""),
            hotkey_toggle: edit(hotkey::DEFAULT_ACCELERATOR),
            updates_auto_check: true,
        }
    }
}

impl Draft {
    /// Fill the form from a full config object and the daemon's metadata.
    pub fn from_config(config: &Value, meta: &Meta) -> Self {
        let sink = str_at(config, &["sink"])
            .unwrap_or_default()
            .trim()
            .to_owned();
        // Older configs kept enablement in `enabled_sinks`; read it so they load sensibly.
        let legacy_enabled: Vec<String> = at(config, &["enabled_sinks"])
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

        let types = &meta.sink_types;
        let mut sinks: Vec<SinkInstance> = Vec::new();
        if let Some(blocks) = at(config, &["sinks"]).and_then(Value::as_object) {
            for (id, block) in blocks {
                let Some(block) = block.as_object() else {
                    continue;
                };
                let guess = legacy_enabled.iter().any(|name| name == id) || *id == sink;
                sinks.push(SinkInstance::from_block(id, block, types, guess));
            }
        }
        if !sink.is_empty() {
            if let Some(instance) = sinks.iter_mut().find(|instance| instance.id == sink) {
                instance.enabled = true;
            } else {
                // The default names no existing entry: show it as an empty instance so it can
                // be filled in or removed.
                let mut block = Map::new();
                block.insert("type".into(), json!(sink));
                sinks.push(SinkInstance::from_block(&sink, &block, types, true));
            }
        }

        let device = str_at(config, &["stt", "device"]).unwrap_or_else(|| "cuda".into());
        let compute_type =
            str_at(config, &["stt", "compute_type"]).unwrap_or_else(|| "float16".into());
        let preview_mode = str_at(config, &["preview", "mode"]).unwrap_or_else(|| "overlay".into());

        Self {
            sink,
            sinks,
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
            keep_dir: edit(
                str_at(config, &["audio", "keep_dir"])
                    .unwrap_or_else(|| DEFAULT_KEEP_DIR.to_owned()),
            ),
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
            hotkey_toggle: edit(
                str_at(config, &["hotkey", "toggle"])
                    .unwrap_or_else(|| hotkey::DEFAULT_ACCELERATOR.to_owned()),
            ),
            updates_auto_check: bool_at(config, &["updates", "auto_check"]).unwrap_or(true),
        }
    }

    /// Every editable value as plain strings, in a fixed order, for the "unsaved changes" check.
    pub fn snapshot(&self) -> Vec<String> {
        let mut out: Vec<String> = vec![self.sink.clone()];
        for instance in &self.sinks {
            out.push(format!(
                "{}|{}|{}|{}|{}",
                instance.id,
                instance.kind,
                instance.label.text,
                u8::from(instance.enabled),
                u8::from(instance.missing_type)
            ));
            for field in &instance.fields {
                out.push(match &field.control {
                    FieldControl::Text(edit) | FieldControl::Number(edit) => {
                        format!("{}={}", field.spec.key, edit.text)
                    }
                    FieldControl::Bool(on) => format!("{}={}", field.spec.key, u8::from(*on)),
                    FieldControl::Choice(value) => format!("{}={}", field.spec.key, value),
                });
            }
        }
        out.extend([
            self.audio_source.text.clone(),
            self.speech_threshold.text.clone(),
            self.silence_hold_ms.text.clone(),
            self.max_seconds.text.clone(),
            self.startup_skip_s.text.clone(),
            u8::from(self.keep_audio).to_string(),
            self.keep_dir.text.clone(),
            self.stt_model.text.clone(),
            self.stt_device.clone(),
            self.stt_compute_type.clone(),
            self.stt_language.text.clone(),
            self.preview_mode.clone(),
            self.overlay_bin.text.clone(),
            self.preview_timeout_s.text.clone(),
            self.outbox_poll_seconds.text.clone(),
            self.backoff_s.text.clone(),
            self.hotkey_toggle.text.clone(),
            u8::from(self.updates_auto_check).to_string(),
        ]);
        out
    }

    // ---------------------------------------------------------------- notes apps

    pub fn instance(&self, id: &str) -> Option<&SinkInstance> {
        self.sinks.iter().find(|instance| instance.id == id)
    }

    pub fn instance_mut(&mut self, id: &str) -> Option<&mut SinkInstance> {
        self.sinks.iter_mut().find(|instance| instance.id == id)
    }

    pub fn sink_enabled(&self, id: &str) -> bool {
        self.instance(id).is_some_and(|instance| instance.enabled)
    }

    /// Turn a notes app on or off. The default app stays on (enforced here and in the view).
    pub fn set_sink_enabled(&mut self, id: &str, on: bool) {
        if !on && self.sink == id {
            return;
        }
        if let Some(instance) = self.instance_mut(id) {
            instance.enabled = on;
        }
    }

    /// Make `id` the default notes app, turning it on if it was off.
    pub fn choose_default(&mut self, id: &str) {
        if let Some(instance) = self.instance_mut(id) {
            instance.enabled = true;
            self.sink = id.to_owned();
        }
    }

    /// Add a new instance of `type_id` with the schema's defaults. The first app also becomes
    /// the default. Returns the new instance's id.
    pub fn add_sink(&mut self, type_id: &str, types: &[SinkType]) -> Option<String> {
        let spec = types.iter().find(|sink_type| sink_type.id == type_id)?;
        let id = unique_sink_id(&spec.id, &self.sinks);
        self.sinks.push(SinkInstance::from_spec(&id, spec));
        if self.sink.trim().is_empty()
            || !self.sinks.iter().any(|instance| instance.id == self.sink)
        {
            self.sink = id.clone();
        }
        Some(id)
    }

    /// Remove a notes app. When it was the default, the first enabled app left takes over (or
    /// the first app at all, switched on), so the draft keeps a valid default while it has apps.
    pub fn remove_sink(&mut self, id: &str) {
        let Some(index) = self.sinks.iter().position(|instance| instance.id == id) else {
            return;
        };
        self.sinks.remove(index);
        if self.sink == id {
            let next = self
                .sinks
                .iter()
                .find(|instance| instance.enabled)
                .or_else(|| self.sinks.first())
                .map(|instance| instance.id.clone());
            self.sink = next.unwrap_or_default();
            let next_default = self.sink.clone();
            if let Some(instance) = self.instance_mut(&next_default) {
                instance.enabled = true;
            }
        }
    }

    /// The control of one notes-app field, for handlers and tests.
    pub fn field_control_mut(&mut self, id: &str, key: &str) -> Option<&mut FieldControl> {
        self.instance_mut(id)?
            .field_mut(key)
            .map(|field| &mut field.control)
    }

    /// Set a text or number field (also used by review scenes).
    pub fn set_field_text(&mut self, id: &str, key: &str, value: &str) -> bool {
        match self.field_control_mut(id, key) {
            Some(FieldControl::Text(edit) | FieldControl::Number(edit)) => {
                edit.replace_text(value);
                true
            }
            Some(FieldControl::Choice(current)) => {
                *current = value.to_owned();
                true
            }
            _ => false,
        }
    }

    // ---------------------------------------------------------------- config.set

    /// Build the full config object from `base` plus the form. Returns every field error when
    /// anything doesn't parse.
    pub fn build_config(&self, base: &Value) -> Result<Value, Vec<(Problem, String)>> {
        let mut errors: Vec<(Problem, String)> = Vec::new();
        let mut root = base.as_object().cloned().unwrap_or_default();

        // --- audio
        let mut audio = section_object(&root, "audio");
        audio.insert("source".into(), json!(self.audio_source.text.trim()));
        if let Some(v) = int_field(
            &mut errors,
            Field::SpeechThreshold,
            &self.speech_threshold.text,
            SPEECH_THRESHOLD_MIN,
            Some(SPEECH_THRESHOLD_MAX),
            "Enter a whole number from 0 to 2000.",
        ) {
            audio.insert("speech_threshold".into(), json!(v));
        }
        if let Some(v) = int_field(
            &mut errors,
            Field::SilenceHold,
            &self.silence_hold_ms.text,
            0,
            None,
            "Enter a whole number of milliseconds, 0 or more.",
        ) {
            audio.insert("silence_hold_ms".into(), json!(v));
        }
        if let Some(v) = int_field(
            &mut errors,
            Field::MaxSeconds,
            &self.max_seconds.text,
            1,
            None,
            "Enter a whole number of seconds, 1 or more.",
        ) {
            audio.insert("max_seconds".into(), json!(v));
        }
        audio.insert("keep_audio".into(), json!(self.keep_audio));
        let keep_dir = self.keep_dir.text.trim().to_owned();
        if keep_dir.is_empty() {
            errors.push((
                Problem::Fixed(Field::KeepDir),
                "Recordings folder is required.".into(),
            ));
        } else {
            audio.insert("keep_dir".into(), json!(keep_dir));
        }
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
            errors.push((
                Problem::Fixed(Field::SttModel),
                "Enter a model name.".into(),
            ));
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
                Problem::Fixed(Field::SttLanguage),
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

        // --- hotkey (the tray grabs `hotkey.toggle`; an empty string disables it)
        let mut hotkey_section = section_object(&root, "hotkey");
        let toggle = self.hotkey_toggle.text.trim().to_owned();
        if let Err(message) = hotkey::validate(&toggle) {
            errors.push((Problem::Fixed(Field::Hotkey), message.to_owned()));
        } else {
            hotkey_section.insert("toggle".into(), json!(toggle));
        }
        root.insert("hotkey".into(), Value::Object(hotkey_section));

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
                Problem::Fixed(Field::OutboxBackoff),
                "Enter seconds separated by commas, like 5, 15, 60.".into(),
            )),
        }
        root.insert("outbox".into(), Value::Object(outbox));

        // --- updates (other keys under [updates] survive)
        let mut updates = section_object(&root, "updates");
        updates.insert("auto_check".into(), json!(self.updates_auto_check));
        root.insert("updates".into(), Value::Object(updates));

        // --- notes apps: `sink` (the default) and `sinks` (one object per instance)
        let default_id = self.sink.trim().to_owned();
        root.remove("enabled_sinks");
        root.insert("sink".into(), json!(default_id));

        let base_sinks = root
            .get("sinks")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        let mut sinks_out = Map::new();
        let mut enabled_count = 0usize;
        for instance in &self.sinks {
            // Unknown keys of an existing app survive; a new app starts from an empty object.
            let mut block = base_sinks
                .get(&instance.id)
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            block.insert("type".into(), json!(instance.kind));
            let label = instance.label.text.trim().to_owned();
            if label.is_empty() {
                errors.push((
                    Problem::SinkLabel(instance.id.clone()),
                    "Enter a name for this notes app.".into(),
                ));
            } else {
                block.insert("label".into(), json!(label));
            }
            block.insert("enabled".into(), json!(instance.enabled));
            if instance.enabled {
                enabled_count += 1;
            }
            for field in &instance.fields {
                let key = field.spec.key.clone();
                let title = field.spec.label.clone();
                match &field.control {
                    FieldControl::Text(edit) => {
                        let value = edit.text.trim().to_owned();
                        if field.spec.required && value.is_empty() {
                            errors.push((
                                Problem::SinkField(instance.id.clone(), key),
                                format!("{title} is required."),
                            ));
                        } else {
                            block.insert(key, json!(value));
                        }
                    }
                    FieldControl::Number(edit) => {
                        let raw = edit.text.trim();
                        if raw.is_empty() && !field.spec.required {
                            block.insert(key, field.spec.default.clone());
                        } else {
                            match number_value(raw) {
                                Some(value) => {
                                    block.insert(key, value);
                                }
                                None => errors.push((
                                    Problem::SinkField(instance.id.clone(), key),
                                    "Enter a number.".into(),
                                )),
                            }
                        }
                    }
                    FieldControl::Bool(on) => {
                        block.insert(key, json!(on));
                    }
                    FieldControl::Choice(value) => {
                        let options: &[FieldOption] = match &field.spec.kind {
                            FieldKind::Choice(options) => options,
                            _ => &[],
                        };
                        let listed = options.is_empty()
                            || options.iter().any(|option| &option.value == value);
                        let blank_not_offered = value.is_empty()
                            && !options.iter().any(|option| option.value.is_empty());
                        if !listed || (field.spec.required && blank_not_offered) {
                            errors.push((
                                Problem::SinkField(instance.id.clone(), key),
                                "Pick one of the options.".into(),
                            ));
                        } else {
                            block.insert(key, json!(value));
                        }
                    }
                }
            }
            sinks_out.insert(instance.id.clone(), Value::Object(block));
        }
        root.insert("sinks".into(), Value::Object(sinks_out));

        // The list as a whole must have apps, a default, and keep the default on.
        if self.sinks.is_empty() {
            errors.push((Problem::Sinks, "Add at least one notes app.".into()));
        } else if enabled_count == 0 {
            errors.push((Problem::Sinks, "Keep at least one notes app on.".into()));
        } else if !self.sinks.iter().any(|instance| instance.id == default_id) {
            errors.push((Problem::Sinks, "Choose a default notes app.".into()));
        } else if !self
            .sinks
            .iter()
            .any(|instance| instance.id == default_id && instance.enabled)
        {
            errors.push((Problem::Sinks, "The default notes app must stay on.".into()));
        }

        if errors.is_empty() {
            Ok(Value::Object(root))
        } else {
            Err(errors)
        }
    }
}

// ---------------------------------------------------------------- speech threshold slider

/// The speech threshold's slider range: a raw int16 RMS level, 0..=2000 in steps of 10.
pub const SPEECH_THRESHOLD_MIN: i64 = 0;
pub const SPEECH_THRESHOLD_MAX: i64 = 2000;
pub const SPEECH_THRESHOLD_STEP: i64 = 10;
/// The daemon's default threshold (about −39 dBFS).
pub const SPEECH_THRESHOLD_DEFAULT: i64 = 350;
/// Where kept recordings go unless the config says otherwise.
pub const DEFAULT_KEEP_DIR: &str = "~/.local/share/pushnote/audio";

/// The draft text as a whole number, if it is one.
pub fn parse_speech_threshold(raw: &str) -> Option<i64> {
    raw.trim().parse::<i64>().ok()
}

/// Where the slider sits for the draft text: the parsed value clamped to the slider's range, or
/// the default when the field doesn't hold a whole number.
pub fn speech_threshold_slider_value(raw: &str) -> i64 {
    parse_speech_threshold(raw)
        .unwrap_or(SPEECH_THRESHOLD_DEFAULT)
        .clamp(SPEECH_THRESHOLD_MIN, SPEECH_THRESHOLD_MAX)
}

/// Snap `value` to the nearest multiple of `step` from `min`, clamped to `min..=max`.
pub fn snap_to_step(value: i64, min: i64, max: i64, step: i64) -> i64 {
    let step = step.max(1);
    let clamped = value.clamp(min, max);
    let steps = ((clamped - min) as f64 / step as f64).round() as i64;
    (min + steps * step).clamp(min, max)
}

/// Snap a speech threshold to the slider's 10-unit step, clamped to 0..=2000.
pub fn snap_speech_threshold(value: i64) -> i64 {
    snap_to_step(
        value,
        SPEECH_THRESHOLD_MIN,
        SPEECH_THRESHOLD_MAX,
        SPEECH_THRESHOLD_STEP,
    )
}

/// A slider position for `value`: 0.0 at `min`, 1.0 at `max`, clamped.
pub fn slider_fraction(value: i64, min: i64, max: i64) -> f32 {
    if max <= min {
        return 0.0;
    }
    ((value - min) as f32 / (max - min) as f32).clamp(0.0, 1.0)
}

/// `fraction` of the way from `min` to `max`, snapped to `step` and clamped to the range.
pub fn value_at_fraction(fraction: f32, min: i64, max: i64, step: i64) -> i64 {
    let fraction = if fraction.is_finite() {
        fraction.clamp(0.0, 1.0)
    } else {
        0.0
    };
    let raw = min as f64 + fraction as f64 * (max - min) as f64;
    snap_to_step(raw.round() as i64, min, max, step)
}

/// The value under the pointer at `x` inside a slider `width` wide whose knob is `knob` wide:
/// the knob's centre follows the pointer between the two ends of the track. Snaps to `step`.
pub fn slider_value_at(x: f32, width: f32, knob: f32, min: i64, max: i64, step: i64) -> i64 {
    let travel = width - knob;
    let fraction = if travel > 0.0 && x.is_finite() && width.is_finite() {
        ((x - knob / 2.0) / travel).clamp(0.0, 1.0)
    } else {
        0.0
    };
    value_at_fraction(fraction, min, max, step)
}

/// A speech threshold on the digital full-scale scale: `20*log10(v/32768)`, or `None` at 0
/// (a threshold of 0 does not gate anything).
pub fn speech_threshold_dbfs(value: i64) -> Option<f64> {
    if value <= 0 {
        return None;
    }
    Some(20.0 * (value as f64 / 32768.0).log10())
}

/// The threshold's level as shown beside the slider: `≈ −39 dBFS`, or `−∞ dBFS` at zero.
pub fn dbfs_text(value: i64) -> String {
    match speech_threshold_dbfs(value) {
        Some(dbfs) => format!("≈ −{} dBFS", dbfs.abs().round() as i64),
        None => "−∞ dBFS".to_owned(),
    }
}

/// `~/notes/audio` with `/home/me` expanded to `/home/me/notes/audio`, for the folder hint.
/// Returns `None` when there is nothing to expand (not `~`-relative, or no home).
pub fn expand_home(raw: &str, home: &str) -> Option<String> {
    let raw = raw.trim();
    let home = home.trim_end_matches('/');
    if raw.is_empty() || home.is_empty() {
        return None;
    }
    if raw == "~" {
        return Some(home.to_owned());
    }
    let rest = raw.strip_prefix("~/")?;
    if rest.is_empty() {
        Some(format!("{home}/"))
    } else {
        Some(format!("{home}/{rest}"))
    }
}

/// The control for a field's current value. `fresh` (a brand-new instance) keeps a choice on one
/// of its options; a loaded value is kept as found so nothing changes behind the user's back.
fn control_for(spec: &FieldSpec, value: &Value, fresh: bool) -> FieldControl {
    match &spec.kind {
        FieldKind::Text => {
            let text = match value {
                Value::String(text) => text.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            FieldControl::Text(TextEdit::new(text))
        }
        FieldKind::Number => {
            let text = match value {
                Value::Number(number) => number.to_string(),
                Value::String(text) => text.clone(),
                _ => scalar_text(&spec.default),
            };
            FieldControl::Number(TextEdit::new(text))
        }
        FieldKind::Bool => FieldControl::Bool(
            value
                .as_bool()
                .unwrap_or_else(|| spec.default.as_bool().unwrap_or(false)),
        ),
        FieldKind::Choice(options) => {
            let mut selected = match value {
                Value::String(text) => text.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            if fresh
                && !options.is_empty()
                && !options.iter().any(|option| option.value == selected)
            {
                selected = options[0].value.clone();
            }
            FieldControl::Choice(selected)
        }
    }
}

fn scalar_text(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Number(number) => number.to_string(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

/// A JSON number from field text: whole numbers stay integers, everything else is a float.
fn number_value(raw: &str) -> Option<Value> {
    if raw.is_empty() {
        return None;
    }
    if !raw.contains(['.', 'e', 'E']) {
        if let Ok(whole) = raw.parse::<i64>() {
            return Some(json!(whole));
        }
    }
    raw.parse::<f64>()
        .ok()
        .filter(|number| number.is_finite())
        .map(|number| json!(number))
}

/// An instance id for a new app: the type id, or `type-2`, `type-3`, … when it is taken.
pub fn unique_sink_id(type_id: &str, taken: &[SinkInstance]) -> String {
    let base = sanitize_id(type_id);
    if !taken.iter().any(|instance| instance.id == base) {
        return base;
    }
    let mut n = 2u32;
    loop {
        let candidate = format!("{base}-{n}");
        if !taken.iter().any(|instance| instance.id == candidate) {
            return candidate;
        }
        n += 1;
    }
}

fn sanitize_id(raw: &str) -> String {
    let cleaned: String = raw
        .trim()
        .to_ascii_lowercase()
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '-'
            }
        })
        .collect();
    let trimmed = cleaned.trim_matches('-').to_owned();
    if trimmed.is_empty() {
        "app".to_owned()
    } else {
        trimmed
    }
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
    errors: &mut Vec<(Problem, String)>,
    field: Field,
    raw: &str,
    min: i64,
    max: Option<i64>,
    message: &str,
) -> Option<i64> {
    match raw.trim().parse::<i64>() {
        Ok(number) if number >= min && max.is_none_or(|max| number <= max) => Some(number),
        _ => {
            errors.push((Problem::Fixed(field), message.to_owned()));
            None
        }
    }
}

fn float_field(
    errors: &mut Vec<(Problem, String)>,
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
            errors.push((Problem::Fixed(field), message.to_owned()));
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Meta;
    use serde_json::json;

    pub fn sample_meta() -> Meta {
        Meta::from_value(&json!({
            "version": "0.1.0",
            "config_path": "/home/me/.config/pushnote/config.toml",
            "audio_sources": [{"id": "alsa_input.usb-x", "label": "USB Mic Mono"}],
            "stt_models": ["large-v3-turbo", "small"],
            "stt_devices": ["cuda", "cpu"],
            "stt_compute_types": ["float16", "int8"],
            "preview_modes": ["overlay", "auto", "kdialog", "none"],
            "sink_types": [
                {"id": "markdown", "label": "Markdown / Obsidian folder", "description": "Daily Markdown files in a folder.", "fields": [
                    {"key": "dir", "label": "Folder", "type": "text", "default": "~/notes/daily", "required": true, "hint": "Point at an Obsidian daily-notes folder or any folder."}
                ]},
                {"id": "notecraft", "label": "Notecraft", "description": "A NoteCraft notebook with a Daily section and one page per day.", "fields": [
                    {"key": "notebook", "label": "Notebook", "type": "text", "default": "Pushnote", "required": true},
                    {"key": "section", "label": "Section", "type": "text", "default": "Daily", "required": true},
                    {"key": "notebooks", "label": "Notebooks folder (optional)", "type": "text", "default": "", "required": false},
                    {"key": "page_format", "label": "Page format", "type": "choice", "default": "cmgfm", "required": false,
                     "options": [{"value": "cmgfm", "label": "Markdown (cmgfm)"}, {"value": "html", "label": "HTML"}, {"value": "", "label": "Notebook default"}]}
                ]},
                {"id": "anchor", "label": "Anchor", "description": "A self-hosted Anchor server.", "fields": [
                    {"key": "base_url", "label": "Server URL", "type": "text", "default": "http://localhost:3240", "required": true},
                    {"key": "token_file", "label": "Token file", "type": "text", "default": "~/.config/pushnote/anchor.token", "required": true},
                    {"key": "tag", "label": "Tag", "type": "text", "default": "voice", "required": true},
                    {"key": "timeout_s", "label": "Timeout (s)", "type": "number", "default": 10, "required": false}
                ]},
                {"id": "command", "label": "Command", "description": "Run your own program with the note JSON on stdin.", "fields": [
                    {"key": "command", "label": "Command", "type": "text", "default": "", "required": true, "hint": "Executable and arguments, e.g. ~/bin/add-to-my-notes"},
                    {"key": "timeout_s", "label": "Timeout (s)", "type": "number", "default": 15, "required": false}
                ]},
                {"id": "webhook", "label": "Webhook", "description": "POST the note JSON to a URL.", "fields": [
                    {"key": "url", "label": "URL", "type": "text", "default": "", "required": true},
                    {"key": "headers", "label": "Headers (JSON, optional)", "type": "text", "default": "", "required": false, "hint": "{\"Authorization\":\"Bearer ...\"}"},
                    {"key": "timeout_s", "label": "Timeout (s)", "type": "number", "default": 10, "required": false}
                ]},
                {"id": "myapp", "label": "My App", "description": "A plugin notes app.", "fields": [
                    {"key": "title", "label": "Title", "type": "text", "default": "starter", "required": true},
                    {"key": "flavour", "label": "Flavour", "type": "choice", "default": "sweet", "required": false,
                     "options": [{"value": "sweet", "label": "Sweet"}, {"value": "salty", "label": "Salty"}]},
                    {"key": "loud", "label": "Loud", "type": "bool", "default": true, "required": false},
                    {"key": "retries", "label": "Retries", "type": "number", "default": 2, "required": false}
                ]}
            ]
        }))
    }

    pub fn sample_config() -> Value {
        json!({
            "sink": "notecraft",
            "audio": {"source": "alsa_input.usb-x", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "keep_dir": "~/notes/kept", "startup_skip_s": 0.6},
            "stt": {"model": "large-v3-turbo", "device": "cuda", "compute_type": "float16", "language": "en"},
            "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
            "hotkey": {"toggle": "Ctrl+Alt+N"},
            "outbox": {"poll_seconds": 2.0, "backoff_s": [5, 15, 60, 300, 900, 3600]},
            "updates": {"auto_check": true},
            "sinks": {
                "notecraft": {"type": "notecraft", "label": "Notecraft", "enabled": true, "notebook": "Pushnote", "section": "Daily", "notebooks": "", "page_format": "cmgfm"},
                "anchor": {"type": "anchor", "label": "Anchor", "enabled": true, "base_url": "http://localhost:3240", "token_file": "~/.config/pushnote/anchor.token", "tag": "voice", "timeout_s": 10.0},
                "markdown": {"type": "markdown", "label": "Markdown folder", "enabled": true, "dir": "~/notes/daily"}
            },
            "future_section": {"kept": true}
        })
    }

    fn errors_of(draft: &Draft, base: &Value) -> Vec<(Problem, String)> {
        draft.build_config(base).expect_err("should not validate")
    }

    #[test]
    fn round_trips_a_config_unchanged_with_original_types() {
        let meta = sample_meta();
        let config = sample_config();
        let draft = Draft::from_config(&config, &meta);
        assert_eq!(draft.sinks.len(), 3);
        let ids: Vec<&str> = draft
            .sinks
            .iter()
            .map(|instance| instance.id.as_str())
            .collect();
        assert_eq!(
            ids,
            ["notecraft", "anchor", "markdown"],
            "config order is kept"
        );
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(
            built, config,
            "unchanged draft rebuilds the same config, unknown keys included"
        );
        assert!(built.get("enabled_sinks").is_none());
        assert!(built["audio"]["speech_threshold"].is_i64());
        assert_eq!(
            built["outbox"]["backoff_s"],
            json!([5, 15, 60, 300, 900, 3600])
        );
        assert_eq!(built["sinks"]["anchor"]["timeout_s"], json!(10.0));
        assert_eq!(built["sinks"]["notecraft"]["page_format"], "cmgfm");
    }

    #[test]
    fn edits_land_in_the_right_places() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.choose_default("markdown");
        draft.set_sink_enabled("anchor", false);
        draft.set_sink_enabled("notecraft", false);
        assert!(draft.set_field_text("markdown", "dir", "~/journal"));
        assert!(
            draft.set_field_text("notecraft", "page_format", "html"),
            "choice values are set like text"
        );
        assert!(draft.set_field_text("notecraft", "notebook", "Inbox"));
        assert!(draft.set_field_text("anchor", "base_url", "https://anchor.example/"));
        assert!(draft.set_field_text("anchor", "timeout_s", "4.5"));
        draft.silence_hold_ms.replace_text("900");
        draft.keep_audio = true;
        draft.keep_dir.replace_text("~/Recordings/pushnote");
        draft.speech_threshold.replace_text("1200");
        draft.startup_skip_s.replace_text("0.25");
        draft.preview_mode = "none".into();
        draft.preview_timeout_s.replace_text("0");
        draft.backoff_s.replace_text("1.5, 10,60");
        draft.stt_device = "cpu".into();
        draft.stt_language.replace_text("pt-BR");
        draft.hotkey_toggle.replace_text("  Ctrl+Shift+Space  ");
        draft.updates_auto_check = false;
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["sink"], "markdown");
        assert_eq!(built["sinks"]["markdown"]["enabled"], true);
        assert_eq!(built["sinks"]["anchor"]["enabled"], false);
        assert_eq!(built["sinks"]["notecraft"]["enabled"], false);
        assert_eq!(built["sinks"]["markdown"]["dir"], "~/journal");
        assert_eq!(built["audio"]["silence_hold_ms"], 900);
        assert_eq!(built["audio"]["keep_audio"], true);
        assert_eq!(built["audio"]["keep_dir"], "~/Recordings/pushnote");
        assert_eq!(built["audio"]["speech_threshold"], 1200);
        assert_eq!(built["audio"]["startup_skip_s"], 0.25);
        assert_eq!(built["sinks"]["notecraft"]["page_format"], "html");
        assert_eq!(built["sinks"]["notecraft"]["notebook"], "Inbox");
        assert_eq!(
            built["sinks"]["anchor"]["base_url"],
            "https://anchor.example/"
        );
        assert_eq!(built["sinks"]["anchor"]["timeout_s"], 4.5);
        assert_eq!(built["preview"]["mode"], "none");
        assert_eq!(built["preview"]["timeout_s"], 0.0);
        assert_eq!(built["outbox"]["backoff_s"], json!([1.5, 10, 60]));
        assert_eq!(built["stt"]["device"], "cpu");
        assert_eq!(built["stt"]["language"], "pt-BR");
        assert_eq!(built["hotkey"]["toggle"], "Ctrl+Shift+Space");
        assert_eq!(built["updates"]["auto_check"], false);
        assert_eq!(
            built["future_section"],
            json!({"kept": true}),
            "unknown sections survive"
        );
    }

    #[test]
    fn empty_choice_option_and_every_field_kind_round_trip() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        let id = draft
            .add_sink("myapp", &meta.sink_types)
            .expect("plugin type");
        assert_eq!(id, "myapp");
        // Defaults from the schema: text, choice, bool, number.
        let instance = draft.instance("myapp").unwrap();
        assert_eq!(instance.label.text, "My App");
        assert_eq!(instance.kind, "myapp");
        assert_eq!(instance.type_label, "My App");
        assert_eq!(instance.type_description, "A plugin notes app.");
        assert!(instance.enabled);
        assert!(
            matches!(&instance.fields.iter().find(|f| f.spec.key == "title").unwrap().control, FieldControl::Text(edit) if edit.text == "starter")
        );
        assert!(
            matches!(&instance.fields.iter().find(|field| field.spec.key == "flavour").unwrap().control, FieldControl::Choice(value) if value == "sweet")
        );
        assert!(matches!(
            &instance
                .fields
                .iter()
                .find(|field| field.spec.key == "loud")
                .unwrap()
                .control,
            FieldControl::Bool(true)
        ));
        assert!(
            matches!(&instance.fields.iter().find(|field| field.spec.key == "retries").unwrap().control, FieldControl::Number(edit) if edit.text == "2")
        );
        // Edit each kind.
        assert!(draft.set_field_text("myapp", "title", "  hello  "));
        if let Some(FieldControl::Choice(value)) = draft.field_control_mut("myapp", "flavour") {
            *value = "salty".into();
        }
        if let Some(FieldControl::Bool(on)) = draft.field_control_mut("myapp", "loud") {
            *on = false;
        }
        assert!(draft.set_field_text("myapp", "retries", "7"));
        draft
            .instance_mut("myapp")
            .unwrap()
            .label
            .replace_text("My Notes");
        // The empty-string option is a real choice, and stays "" on the wire.
        if let Some(FieldControl::Choice(value)) =
            draft.field_control_mut("notecraft", "page_format")
        {
            *value = String::new();
        }
        let built = draft.build_config(&config).expect("valid");
        let block = &built["sinks"]["myapp"];
        assert_eq!(block["type"], "myapp");
        assert_eq!(block["label"], "My Notes");
        assert_eq!(block["enabled"], true);
        assert_eq!(block["title"], "hello");
        assert_eq!(block["flavour"], "salty");
        assert_eq!(block["loud"], false);
        assert_eq!(block["retries"], 7, "whole numbers stay integers");
        assert_eq!(built["sinks"]["notecraft"]["page_format"], "");
    }

    #[test]
    fn adding_an_instance_generates_unique_ids_and_first_one_is_default() {
        let meta = sample_meta();
        let empty = json!({"sink": "", "sinks": {}});
        let mut draft = Draft::from_config(&empty, &meta);
        assert!(draft.sinks.is_empty());
        assert!(
            draft.add_sink("nope", &meta.sink_types).is_none(),
            "unknown type adds nothing"
        );
        assert_eq!(
            draft.add_sink("command", &meta.sink_types).as_deref(),
            Some("command")
        );
        assert_eq!(draft.sink, "command", "the first app becomes the default");
        assert_eq!(draft.instance("command").unwrap().label.text, "Command");
        assert_eq!(draft.instance("command").unwrap().enabled, true);
        assert_eq!(
            draft.add_sink("command", &meta.sink_types).as_deref(),
            Some("command-2")
        );
        assert_eq!(draft.sink, "command", "later apps do not steal the default");
        assert_eq!(
            draft.add_sink("command", &meta.sink_types).as_deref(),
            Some("command-3")
        );
        // Ids already in the config count as taken, and the type id is sanitised.
        let taken = json!({"sink": "notecraft-2", "sinks": {"notecraft-2": {"type": "notecraft", "label": "Second", "enabled": true}}});
        let mut draft = Draft::from_config(&taken, &meta);
        assert_eq!(
            draft.add_sink("notecraft", &meta.sink_types).as_deref(),
            Some("notecraft")
        );
        assert_eq!(
            draft.add_sink("notecraft", &meta.sink_types).as_deref(),
            Some("notecraft-3")
        );
        assert_eq!(sanitize_id("My App!"), "my-app");
        assert_eq!(sanitize_id("  "), "app");
    }

    #[test]
    fn removing_the_default_passes_it_to_the_next_enabled_app() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.set_sink_enabled("anchor", false);
        draft.remove_sink("notecraft");
        assert_eq!(
            draft.sink, "markdown",
            "first enabled app left takes the default"
        );
        let ids: Vec<&str> = draft
            .sinks
            .iter()
            .map(|instance| instance.id.as_str())
            .collect();
        assert_eq!(ids, ["anchor", "markdown"]);
        // Removing the default when nothing else is enabled switches the next app on.
        draft.remove_sink("markdown");
        assert_eq!(draft.sink, "anchor");
        assert!(draft.sink_enabled("anchor"));
        // Removing a non-default app leaves the default alone; removing the last one clears it.
        draft.choose_default("anchor");
        draft.remove_sink("anchor");
        assert_eq!(draft.sink, "");
        assert!(draft.sinks.is_empty());
        let errors = errors_of(&draft, &config);
        assert!(
            errors.iter().any(|(problem, _)| *problem == Problem::Sinks),
            "{errors:?}"
        );
    }

    #[test]
    fn the_default_cannot_be_switched_off_and_choosing_turns_it_on() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.set_sink_enabled("notecraft", false);
        assert!(draft.sink_enabled("notecraft"), "the default stays on");
        draft.choose_default("anchor");
        draft.set_sink_enabled("notecraft", false);
        assert!(!draft.sink_enabled("notecraft"));
        draft.set_sink_enabled("anchor", false);
        assert!(draft.sink_enabled("anchor"));
        draft.choose_default("notecraft");
        assert!(draft.sink_enabled("notecraft"));
    }

    #[test]
    fn invalid_drafts_report_every_problem() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.set_field_text("notecraft", "notebook", "   ");
        draft
            .instance_mut("notecraft")
            .unwrap()
            .label
            .replace_text(" ");
        assert!(
            !draft.set_field_text("anchor", "nope", "x"),
            "unknown fields are not editable"
        );
        let mut errors = errors_of(&draft, &config);
        let problems: Vec<&Problem> = errors.iter().map(|(problem, _)| problem).collect();
        assert!(
            problems.contains(&&Problem::SinkLabel("notecraft".into())),
            "{errors:?}"
        );
        assert!(
            problems.contains(&&Problem::SinkField("notecraft".into(), "notebook".into())),
            "{errors:?}"
        );
        assert!(
            !problems.contains(&&Problem::SinkField("notecraft".into(), "section".into())),
            "section is fine"
        );

        // Numbers, required text and choice values on the plugin type.
        draft.add_sink("myapp", &meta.sink_types);
        draft.set_field_text("myapp", "title", "");
        draft.set_field_text("myapp", "retries", "many");
        if let Some(FieldControl::Choice(value)) = draft.field_control_mut("myapp", "flavour") {
            *value = "umami".into();
        }
        errors = errors_of(&draft, &config);
        let has = |id: &str, key: &str| {
            errors
                .iter()
                .any(|(problem, _)| *problem == Problem::SinkField(id.into(), key.into()))
        };
        assert!(has("myapp", "title"), "{errors:?}");
        assert!(has("myapp", "retries"), "{errors:?}");
        assert!(has("myapp", "flavour"), "{errors:?}");
        let title_error = errors
            .iter()
            .find(|(problem, _)| *problem == Problem::SinkField("myapp".into(), "title".into()))
            .unwrap();
        assert_eq!(title_error.1, "Title is required.");
        // A required text field added fresh fails until filled.
        draft.set_field_text("myapp", "retries", "3");
        if let Some(FieldControl::Choice(value)) = draft.field_control_mut("myapp", "flavour") {
            *value = "sweet".into();
        }
        draft.set_field_text("myapp", "title", "ok");
        draft.set_field_text("notecraft", "notebook", "Pushnote");
        draft
            .instance_mut("notecraft")
            .unwrap()
            .label
            .replace_text("Notecraft");
        assert!(draft.build_config(&config).is_ok());

        // Whole-list rules, forced past the view's guards.
        let mut broken = Draft::from_config(&config, &meta);
        broken.sink = "ghost".into();
        let errors = errors_of(&broken, &config);
        assert!(
            errors
                .iter()
                .any(|(problem, msg)| *problem == Problem::Sinks
                    && msg == "Choose a default notes app."),
            "{errors:?}"
        );
        let mut broken = Draft::from_config(&config, &meta);
        broken.instance_mut("notecraft").unwrap().enabled = false;
        let errors = errors_of(&broken, &config);
        assert!(
            errors
                .iter()
                .any(|(problem, msg)| *problem == Problem::Sinks
                    && msg == "The default notes app must stay on."),
            "{errors:?}"
        );
        let mut broken = Draft::from_config(&config, &meta);
        for instance in &mut broken.sinks {
            instance.enabled = false;
        }
        let errors = errors_of(&broken, &config);
        assert!(
            errors
                .iter()
                .any(|(problem, msg)| *problem == Problem::Sinks
                    && msg == "Keep at least one notes app on."),
            "{errors:?}"
        );
    }

    #[test]
    fn required_empty_fields_block_the_save() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        let id = draft.add_sink("webhook", &meta.sink_types).unwrap();
        assert_eq!(id, "webhook");
        let errors = errors_of(&draft, &config);
        assert_eq!(errors.len(), 1, "{errors:?}");
        assert_eq!(
            errors[0].0,
            Problem::SinkField("webhook".into(), "url".into())
        );
        assert_eq!(errors[0].1, "URL is required.");
        // The hint is shown, the optional headers field may stay empty.
        let headers = draft
            .instance("webhook")
            .unwrap()
            .fields
            .iter()
            .find(|field| field.spec.key == "headers")
            .unwrap();
        assert_eq!(
            headers.spec.hint.as_deref(),
            Some("{\"Authorization\":\"Bearer ...\"}")
        );
        assert!(!headers.spec.required);
        draft.set_field_text("webhook", "url", "https://hooks.example/pushnote");
        draft.set_field_text("webhook", "headers", "{\"Authorization\":\"Bearer x\"}");
        let built = draft.build_config(&config).expect("valid once url is set");
        assert_eq!(
            built["sinks"]["webhook"]["url"],
            "https://hooks.example/pushnote"
        );
        assert_eq!(
            built["sinks"]["webhook"]["headers"],
            "{\"Authorization\":\"Bearer x\"}"
        );
        assert_eq!(
            built["sinks"]["webhook"]["timeout_s"],
            json!(10),
            "untouched number uses its default"
        );
        // Empty optional number falls back to the schema default.
        draft.set_field_text("webhook", "timeout_s", "");
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["sinks"]["webhook"]["timeout_s"], json!(10));
    }

    #[test]
    fn legacy_payloads_load_and_are_saved_in_the_new_shape() {
        let meta = sample_meta();
        // Old shape: no `type`/`label`/`enabled` in the blocks, enablement in `enabled_sinks`.
        let legacy = json!({
            "sink": "anchor",
            "enabled_sinks": ["anchor", "markdown"],
            "audio": {"source": "", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "startup_skip_s": 0.6},
            "stt": {"model": "small", "device": "cuda", "compute_type": "float16", "language": "en"},
            "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
            "outbox": {"poll_seconds": 2.0, "backoff_s": [5, 15]},
            "sinks": {
                "anchor": {"base_url": "http://localhost:3240", "token_file": "~/.anchor.token", "tag": "voice", "timeout_s": 10.0},
                "markdown": {"dir": "~/notes/daily"},
                "custom": {"type": "unknown-plugin", "label": "Custom", "enabled": true, "x": 1}
            }
        });
        let draft = Draft::from_config(&legacy, &meta);
        assert_eq!(draft.sink, "anchor");
        assert!(draft.sink_enabled("anchor") && draft.sink_enabled("markdown"));
        assert!(
            draft.sink_enabled("custom"),
            "an explicit `enabled` wins over the legacy list"
        );
        let anchor = draft.instance("anchor").unwrap();
        assert_eq!(anchor.kind, "anchor", "type defaults to the id");
        assert_eq!(anchor.label.text, "Anchor", "label comes from the type");
        let custom = draft.instance("custom").unwrap();
        assert!(custom.missing_type);
        assert_eq!(custom.kind, "unknown-plugin");
        assert!(custom.fields.is_empty());
        let built = draft.build_config(&legacy).expect("valid");
        assert!(
            built.get("enabled_sinks").is_none(),
            "the old key is never sent again"
        );
        assert_eq!(built["sink"], "anchor");
        assert_eq!(built["sinks"]["anchor"]["type"], "anchor");
        assert_eq!(built["sinks"]["anchor"]["label"], "Anchor");
        assert_eq!(built["sinks"]["anchor"]["enabled"], true);
        assert_eq!(built["sinks"]["markdown"]["enabled"], true);
        assert_eq!(
            built["sinks"]["custom"],
            json!({"type": "unknown-plugin", "label": "Custom", "enabled": true, "x": 1}),
            "an unknown app type is kept as it was"
        );
        assert_eq!(
            built["audio"]["keep_dir"], DEFAULT_KEEP_DIR,
            "a config from before keep_dir gets the default folder"
        );
        assert_eq!(
            built["hotkey"]["toggle"], "Meta+Alt+N",
            "a config from before the hotkey section gets the default shortcut"
        );
        assert_eq!(
            built["updates"],
            json!({"auto_check": true}),
            "a config from before the updates section defaults auto-check on"
        );
    }

    #[test]
    fn extra_keys_inside_an_app_survive_a_save() {
        let meta = sample_meta();
        let mut config = sample_config();
        config["sinks"]["anchor"]["extra_note"] = json!("keep me");
        let draft = Draft::from_config(&config, &meta);
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["sinks"]["anchor"]["extra_note"], "keep me");
    }

    #[test]
    fn snapshot_tracks_every_edit() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        let before = draft.snapshot();
        assert_eq!(before, Draft::from_config(&config, &meta).snapshot());
        draft.set_field_text("anchor", "tag", "changed");
        assert_ne!(before, draft.snapshot());
        let mut draft = Draft::from_config(&config, &meta);
        draft.add_sink("command", &meta.sink_types);
        assert_ne!(before, draft.snapshot(), "adding an app is an edit");
        let mut draft = Draft::from_config(&config, &meta);
        draft.choose_default("markdown");
        assert_ne!(before, draft.snapshot());
        let mut draft = Draft::from_config(&config, &meta);
        draft.hotkey_toggle.replace_text("Shift+F9");
        assert_ne!(before, draft.snapshot(), "recording a shortcut is an edit");
        let mut draft = Draft::from_config(&config, &meta);
        draft.updates_auto_check = false;
        assert_ne!(before, draft.snapshot(), "toggling auto-check is an edit");
    }

    #[test]
    fn speech_threshold_slider_maps_snaps_and_reads_in_dbfs() {
        assert_eq!(parse_speech_threshold(" 350 "), Some(350));
        assert_eq!(parse_speech_threshold("3.5"), None);
        assert_eq!(parse_speech_threshold(""), None);
        assert_eq!(speech_threshold_slider_value("350"), 350);
        assert_eq!(speech_threshold_slider_value("9999"), SPEECH_THRESHOLD_MAX);
        assert_eq!(speech_threshold_slider_value("-5"), SPEECH_THRESHOLD_MIN);
        assert_eq!(
            speech_threshold_slider_value("soon"),
            SPEECH_THRESHOLD_DEFAULT
        );

        assert_eq!(snap_to_step(354, 0, 2000, 10), 350);
        assert_eq!(snap_to_step(355, 0, 2000, 10), 360);
        assert_eq!(snap_to_step(9999, 0, 2000, 10), 2000);
        assert_eq!(snap_to_step(-40, 0, 2000, 10), 0);
        assert_eq!(snap_speech_threshold(351), 350);

        assert_eq!(slider_fraction(0, 0, 2000), 0.0);
        assert_eq!(slider_fraction(350, 0, 2000), 0.175);
        assert_eq!(slider_fraction(2000, 0, 2000), 1.0);
        assert_eq!(slider_fraction(5000, 0, 2000), 1.0);
        assert_eq!(
            slider_fraction(10, 10, 10),
            0.0,
            "an empty range sits at the start"
        );

        // Slider geometry: the knob centre follows the pointer, x runs from 0 to width.
        let knob = 18.0;
        let width = 218.0; // travel = 200 px for 0..=2000
        assert_eq!(slider_value_at(0.0, width, knob, 0, 2000, 10), 0);
        assert_eq!(slider_value_at(9.0, width, knob, 0, 2000, 10), 0);
        assert_eq!(slider_value_at(109.0, width, knob, 0, 2000, 10), 1000);
        assert_eq!(slider_value_at(218.0, width, knob, 0, 2000, 10), 2000);
        assert_eq!(
            slider_value_at(-30.0, width, knob, 0, 2000, 10),
            0,
            "dragging past the left end clamps"
        );
        assert_eq!(
            slider_value_at(400.0, width, knob, 0, 2000, 10),
            2000,
            "dragging past the right end clamps"
        );
        assert_eq!(
            slider_value_at(5.0, 10.0, knob, 0, 2000, 10),
            0,
            "a slider narrower than its knob sits at the start"
        );
        // 350 sits at 9 + 0.175 * 200 = 44 px.
        assert_eq!(slider_value_at(44.0, width, knob, 0, 2000, 10), 350);

        // dBFS: 20*log10(v/32768) rounded to a whole dB; 0 has no finite level.
        assert_eq!(dbfs_text(0), "−∞ dBFS");
        assert_eq!(dbfs_text(350), "≈ −39 dBFS");
        assert_eq!(dbfs_text(2000), "≈ −24 dBFS");
        assert_eq!(dbfs_text(3277), "≈ −20 dBFS");
        let dbfs = speech_threshold_dbfs(350).expect("finite");
        assert!((dbfs - (-39.4307)).abs() < 0.01, "{dbfs}");
        assert_eq!(speech_threshold_dbfs(0), None);
        assert_eq!(speech_threshold_dbfs(-10), None);
        assert!(
            speech_threshold_dbfs(100).unwrap() < speech_threshold_dbfs(1000).unwrap(),
            "a lower threshold is a quieter level"
        );

        assert_eq!(
            expand_home("~/notes/audio", "/home/me"),
            Some("/home/me/notes/audio".into())
        );
        assert_eq!(expand_home("~", "/home/me/"), Some("/home/me".into()));
        assert_eq!(expand_home("/abs/path", "/home/me"), None);
        assert_eq!(expand_home("~other/x", "/home/me"), None);
        assert_eq!(expand_home("~/notes", ""), None);
    }

    #[test]
    fn speech_threshold_must_stay_inside_the_slider_range() {
        let meta = sample_meta();
        let config = sample_config();
        let mut draft = Draft::from_config(&config, &meta);
        draft.speech_threshold.replace_text("2001");
        let errors = errors_of(&draft, &config);
        assert!(
            errors.iter().any(|(problem, message)| *problem
                == Problem::Fixed(Field::SpeechThreshold)
                && message == "Enter a whole number from 0 to 2000."),
            "{errors:?}"
        );
        draft.speech_threshold.replace_text("soon");
        let errors = errors_of(&draft, &config);
        assert!(errors
            .iter()
            .any(|(problem, _)| *problem == Problem::Fixed(Field::SpeechThreshold)));
        draft.speech_threshold.replace_text("2000");
        let built = draft
            .build_config(&config)
            .expect("valid at the top of the range");
        assert_eq!(built["audio"]["speech_threshold"], 2000);
        draft.speech_threshold.replace_text("0");
        let built = draft.build_config(&config).expect("valid at zero");
        assert_eq!(built["audio"]["speech_threshold"], 0);
    }

    #[test]
    fn keep_dir_round_trips_defaults_and_requires_a_value() {
        let meta = sample_meta();
        let config = sample_config();
        let draft = Draft::from_config(&config, &meta);
        assert_eq!(draft.keep_dir.text, "~/notes/kept");
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["audio"]["keep_dir"], "~/notes/kept");

        let mut draft = Draft::from_config(&config, &meta);
        draft.keep_dir.replace_text("  ~/Recordings/pushnote  ");
        draft.keep_audio = true;
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["audio"]["keep_dir"], "~/Recordings/pushnote");
        assert_eq!(built["audio"]["keep_audio"], true);

        draft.keep_dir.replace_text("   ");
        let errors = errors_of(&draft, &config);
        assert!(
            errors.iter().any(
                |(problem, message)| *problem == Problem::Fixed(Field::KeepDir)
                    && message == "Recordings folder is required."
            ),
            "{errors:?}"
        );

        // A config from before keep_dir existed gets the default folder on the next save.
        let mut old = sample_config();
        old["audio"].as_object_mut().unwrap().remove("keep_dir");
        let draft = Draft::from_config(&old, &meta);
        assert_eq!(draft.keep_dir.text, DEFAULT_KEEP_DIR);
        let built = draft.build_config(&old).expect("valid");
        assert_eq!(built["audio"]["keep_dir"], DEFAULT_KEEP_DIR);

        // An empty string from the daemon stays empty in the form (and is flagged on save).
        let mut blank = sample_config();
        blank["audio"]["keep_dir"] = json!("");
        let draft = Draft::from_config(&blank, &meta);
        assert_eq!(draft.keep_dir.text, "");
        let errors = errors_of(&draft, &blank);
        assert!(errors
            .iter()
            .any(|(problem, _)| *problem == Problem::Fixed(Field::KeepDir)));
    }

    #[test]
    fn hotkey_round_trips_defaults_and_validates() {
        let meta = sample_meta();
        let config = sample_config();
        let draft = Draft::from_config(&config, &meta);
        assert_eq!(draft.hotkey_toggle.text, "Ctrl+Alt+N");
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["hotkey"]["toggle"], "Ctrl+Alt+N");

        // A config from before the hotkey section gets the default; the saved payload carries it.
        let mut old = sample_config();
        old.as_object_mut().unwrap().remove("hotkey");
        let draft = Draft::from_config(&old, &meta);
        assert_eq!(draft.hotkey_toggle.text, "Meta+Alt+N");
        let built = draft.build_config(&old).expect("valid");
        assert_eq!(built["hotkey"], json!({"toggle": "Meta+Alt+N"}));

        // Cleared (whitespace only) means disabled; other keys under `hotkey` survive.
        let mut extra = sample_config();
        extra["hotkey"]["future_key"] = json!("keep me");
        let mut draft = Draft::from_config(&extra, &meta);
        draft.hotkey_toggle.replace_text("   ");
        let built = draft.build_config(&extra).expect("valid");
        assert_eq!(
            built["hotkey"],
            json!({"toggle": "", "future_key": "keep me"})
        );

        // Invalid shortcuts never reach the daemon and name the field inline.
        let mut draft = Draft::from_config(&config, &meta);
        for bad in ["Ctrl+Nope", "N", "Ctrl+Alt", "Ctrl+N+Alt", "Hyper+A"] {
            draft.hotkey_toggle.replace_text(bad);
            let errors = errors_of(&draft, &config);
            assert!(
                errors.iter().any(
                    |(problem, message)| *problem == Problem::Fixed(Field::Hotkey)
                        && message == hotkey::HOTKEY_HINT
                ),
                "{bad}: {errors:?}"
            );
        }
        draft.hotkey_toggle.replace_text("Alt+/");
        assert!(draft.build_config(&config).is_ok());
    }

    #[test]
    fn updates_auto_check_round_trips_defaults_and_preserves_extra_keys() {
        let meta = sample_meta();
        let config = sample_config();
        let draft = Draft::from_config(&config, &meta);
        assert!(draft.updates_auto_check);
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["updates"], json!({"auto_check": true}));

        // Toggling it off lands in `updates.auto_check`.
        let mut draft = Draft::from_config(&config, &meta);
        draft.updates_auto_check = false;
        let built = draft.build_config(&config).expect("valid");
        assert_eq!(built["updates"], json!({"auto_check": false}));

        // Other keys under [updates] survive, like every other section.
        let mut extra = sample_config();
        extra["updates"]["future_key"] = json!("keep me");
        let mut draft = Draft::from_config(&extra, &meta);
        assert!(draft.updates_auto_check);
        draft.updates_auto_check = false;
        let built = draft.build_config(&extra).expect("valid");
        assert_eq!(
            built["updates"],
            json!({"auto_check": false, "future_key": "keep me"})
        );

        // An older config without [updates] defaults on and saves the section.
        let mut old = sample_config();
        old.as_object_mut().unwrap().remove("updates");
        let draft = Draft::from_config(&old, &meta);
        assert!(draft.updates_auto_check);
        let built = draft.build_config(&old).expect("valid");
        assert_eq!(built["updates"], json!({"auto_check": true}));

        // A non-boolean value falls back to the default instead of erroring.
        let mut odd = sample_config();
        odd["updates"]["auto_check"] = json!("yes");
        assert!(Draft::from_config(&odd, &meta).updates_auto_check);
        odd["updates"]["auto_check"] = json!(false);
        assert!(!Draft::from_config(&odd, &meta).updates_auto_check);
    }

    #[test]
    fn backoff_language_and_number_parsing() {
        assert_eq!(
            parse_backoff("5, 15, 60"),
            Ok(vec![json!(5), json!(15), json!(60)])
        );
        assert_eq!(parse_backoff(" 2.5  4 "), Ok(vec![json!(2.5), json!(4)]));
        assert!(parse_backoff("").is_err());
        assert!(parse_backoff("5, x").is_err());
        assert!(parse_backoff("5, -1").is_err());
        assert!(valid_language("en"));
        assert!(valid_language("pt-BR"));
        assert!(valid_language("zh_Hans"));
        assert!(!valid_language("e"));
        assert!(!valid_language("en us"));
        assert!(!valid_language(""));
        assert_eq!(number_value("10"), Some(json!(10)));
        assert_eq!(number_value("-2"), Some(json!(-2)));
        assert_eq!(number_value("10.5"), Some(json!(10.5)));
        assert_eq!(number_value("1e2"), Some(json!(100.0)));
        assert_eq!(number_value(""), None);
        assert_eq!(number_value("ten"), None);
        assert_eq!(number_value("NaN"), None);
        assert_eq!(number_value("inf"), None);
    }
}
