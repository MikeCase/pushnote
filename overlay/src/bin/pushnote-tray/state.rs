//! Settings window state: the loaded config, the draft form, save/load status and the daemon
//! status shown in the header.

use std::sync::mpsc::Sender;

use serde_json::Value;

use crate::config_model::{Draft, Field, Problem};
use crate::model::{ConfigBundle, DaemonStatus, Meta};

/// Work for the background thread that owns the daemon socket.
pub enum Job {
    /// Tray click or "Settings…": load the config unless the window is already open, then open it.
    OpenSettings,
    Reload,
    Save(Value),
    Retry,
}

/// The settings window's sidebar sections.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pane {
    Apps,
    Audio,
    Stt,
    Preview,
}

impl Pane {
    pub const ALL: [Pane; 4] = [Pane::Apps, Pane::Audio, Pane::Stt, Pane::Preview];

    pub fn key(self) -> &'static str {
        match self {
            Pane::Apps => "apps",
            Pane::Audio => "audio",
            Pane::Stt => "stt",
            Pane::Preview => "preview",
        }
    }

    pub fn title(self) -> &'static str {
        match self {
            Pane::Apps => "Notes apps",
            Pane::Audio => "Audio",
            Pane::Stt => "Speech to text",
            Pane::Preview => "Preview & outbox",
        }
    }

    pub fn blurb(self) -> &'static str {
        match self {
            Pane::Apps => "Where notes go, and which apps the preview can offer.",
            Pane::Audio => "How pushnote listens to your microphone.",
            Pane::Stt => "The Whisper model that turns recordings into text.",
            Pane::Preview => "How transcripts are confirmed, and how failed saves are retried.",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SaveState {
    Idle,
    Saving,
    Saved,
    Failed(String),
}

pub struct State {
    pub jobs: Sender<Job>,
    pub pane: Pane,
    /// True while the "Add notes app" type chooser is showing over the pane.
    pub add_open: bool,
    pub daemon: DaemonStatus,
    /// The config object last received from the daemon; the base `config.set` is built on.
    pub loaded: Option<Value>,
    pub meta: Meta,
    pub draft: Draft,
    /// `draft.snapshot()` at the last load or successful save.
    pub baseline: Vec<String>,
    /// Why the last `config.get` failed, if it did.
    pub load_error: Option<String>,
    pub loading: bool,
    pub save: SaveState,
    pub field_errors: Vec<(Problem, String)>,
}

impl State {
    pub fn new(jobs: Sender<Job>) -> Self {
        Self {
            jobs,
            pane: Pane::Apps,
            add_open: false,
            daemon: DaemonStatus::default(),
            loaded: None,
            meta: Meta::default(),
            draft: Draft::default(),
            baseline: Vec::new(),
            load_error: None,
            loading: false,
            save: SaveState::Idle,
            field_errors: Vec::new(),
        }
    }

    /// The validation message for a fixed (audio / speech / preview / outbox) field.
    pub fn error_for(&self, field: Field) -> Option<&str> {
        self.field_errors
            .iter()
            .find(|(problem, _)| *problem == Problem::Fixed(field))
            .map(|(_, message)| message.as_str())
    }

    /// The validation message for a notes-app field.
    pub fn sink_field_error(&self, id: &str, key: &str) -> Option<&str> {
        self.field_errors
            .iter()
            .find(|(problem, _)| matches!(problem, Problem::SinkField(instance, field) if instance == id && field == key))
            .map(|(_, message)| message.as_str())
    }

    /// The validation message for a notes-app's name.
    pub fn sink_label_error(&self, id: &str) -> Option<&str> {
        self.field_errors
            .iter()
            .find(|(problem, _)| matches!(problem, Problem::SinkLabel(instance) if instance == id))
            .map(|(_, message)| message.as_str())
    }

    /// The validation message about the notes-apps list as a whole.
    pub fn sinks_error(&self) -> Option<&str> {
        self.field_errors
            .iter()
            .find(|(problem, _)| *problem == Problem::Sinks)
            .map(|(_, message)| message.as_str())
    }

    pub fn is_dirty(&self) -> bool {
        self.loaded.is_some() && self.draft.snapshot() != self.baseline
    }

    /// A field, switch or choice changed: drop stale validation and save messages.
    pub fn edited(&mut self) {
        self.field_errors.clear();
        if matches!(self.save, SaveState::Saved | SaveState::Failed(_)) {
            self.save = SaveState::Idle;
        }
    }

    // ---------------------------------------------------------------- notes apps

    pub fn open_add(&mut self) {
        self.add_open = true;
    }

    pub fn close_add(&mut self) {
        self.add_open = false;
    }

    /// Add an instance of `type_id` from the chooser, then close the chooser.
    pub fn add_sink(&mut self, type_id: &str) {
        if self
            .draft
            .add_sink(type_id, &self.meta.sink_types)
            .is_some()
        {
            self.close_add();
            self.edited();
        }
    }

    pub fn remove_sink(&mut self, id: &str) {
        self.draft.remove_sink(id);
        self.edited();
    }

    pub fn set_sink_enabled(&mut self, sink: &str, on: bool) {
        self.draft.set_sink_enabled(sink, on);
        self.edited();
    }

    pub fn choose_default(&mut self, sink: &str) {
        self.draft.choose_default(sink);
        self.edited();
    }

    // ---------------------------------------------------------------- daemon events

    pub fn on_status(&mut self, status: DaemonStatus) {
        self.daemon = status;
    }

    pub fn on_loaded(&mut self, result: Result<ConfigBundle, String>) {
        self.loading = false;
        match result {
            Ok(bundle) => {
                self.apply_config(bundle.config, bundle.meta);
                self.load_error = None;
                self.save = SaveState::Idle;
            }
            Err(error) => self.load_error = Some(error),
        }
    }

    pub fn on_saved(&mut self, result: Result<Value, String>) {
        match result {
            Ok(config) => {
                let meta = self.meta.clone();
                self.apply_config(config, meta);
                self.load_error = None;
                self.save = SaveState::Saved;
            }
            Err(error) => self.save = SaveState::Failed(format!("Couldn't save — {error}")),
        }
    }

    fn apply_config(&mut self, config: Value, meta: Meta) {
        self.meta = meta;
        self.draft = Draft::from_config(&config, &self.meta);
        self.baseline = self.draft.snapshot();
        self.loaded = Some(config);
        self.field_errors.clear();
        self.add_open = false;
    }

    pub fn request_reload(&mut self) {
        if self.loading {
            return;
        }
        self.loading = true;
        self.load_error = None;
        self.field_errors.clear();
        self.add_open = false;
        if matches!(self.save, SaveState::Saved | SaveState::Failed(_)) {
            self.save = SaveState::Idle;
        }
        let _ = self.jobs.send(Job::Reload);
    }

    /// Save (button or Ctrl+S): check the draft, then hand the full config to the worker.
    pub fn request_save(&mut self) {
        if self.loading || matches!(self.save, SaveState::Saving) || !self.is_dirty() {
            return;
        }
        let Some(base) = self.loaded.clone() else {
            return;
        };
        match self.draft.build_config(&base) {
            Ok(config) => {
                self.field_errors.clear();
                self.add_open = false;
                self.save = SaveState::Saving;
                let _ = self.jobs.send(Job::Save(config));
            }
            Err(errors) => {
                self.field_errors = errors;
                self.save = SaveState::Idle;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Meta;
    use serde_json::json;

    fn bundle() -> ConfigBundle {
        ConfigBundle {
            config: json!({
                "sink": "notecraft",
                "audio": {"source": "", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "startup_skip_s": 0.6},
                "stt": {"model": "small", "device": "cuda", "compute_type": "float16", "language": "en"},
                "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
                "outbox": {"poll_seconds": 2.0, "backoff_s": [5, 15]},
                "sinks": {
                    "notecraft": {"type": "notecraft", "label": "Notecraft", "enabled": true, "notebook": "Pushnote", "section": "Daily", "notebooks": "", "page_format": "cmgfm"},
                    "anchor": {"type": "anchor", "label": "Anchor", "enabled": true, "base_url": "http://localhost:3240", "token_file": "~/.anchor.token", "tag": "voice", "timeout_s": 10.0}
                }
            }),
            meta: Meta::from_value(&json!({
                "sink_types": [
                    {"id": "notecraft", "label": "Notecraft", "description": "A notebook.", "fields": [
                        {"key": "notebook", "label": "Notebook", "type": "text", "default": "Pushnote", "required": true},
                        {"key": "section", "label": "Section", "type": "text", "default": "Daily", "required": true},
                        {"key": "notebooks", "label": "Notebooks folder (optional)", "type": "text", "default": "", "required": false},
                        {"key": "page_format", "label": "Page format", "type": "choice", "default": "cmgfm",
                         "options": [{"value": "cmgfm", "label": "Markdown (cmgfm)"}, {"value": "", "label": "Notebook default"}]}
                    ]},
                    {"id": "anchor", "label": "Anchor", "description": "An Anchor server.", "fields": [
                        {"key": "base_url", "label": "Server URL", "type": "text", "default": "http://localhost:3240", "required": true},
                        {"key": "token_file", "label": "Token file", "type": "text", "default": "~/.anchor.token", "required": true},
                        {"key": "tag", "label": "Tag", "type": "text", "default": "voice", "required": true},
                        {"key": "timeout_s", "label": "Timeout (s)", "type": "number", "default": 10}
                    ]},
                    {"id": "webhook", "label": "Webhook", "description": "POST the note JSON to a URL.", "fields": [
                        {"key": "url", "label": "URL", "type": "text", "default": "", "required": true},
                        {"key": "timeout_s", "label": "Timeout (s)", "type": "number", "default": 10}
                    ]}
                ]
            })),
        }
    }

    #[test]
    fn saves_send_the_full_config_and_apply_the_answer() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        assert!(!state.is_dirty());
        assert!(matches!(state.save, SaveState::Idle));

        // Edit: the default moves to Anchor and Anchor's tag changes.
        state.choose_default("anchor");
        assert!(state.draft.set_field_text("anchor", "tag", "work"));
        assert!(state.is_dirty());
        state.request_save();
        assert!(matches!(state.save, SaveState::Saving));
        let Job::Save(config) = rx.try_recv().expect("a save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["sink"], "anchor");
        assert_eq!(config["sinks"]["anchor"]["tag"], "work");
        assert_eq!(config["sinks"]["anchor"]["enabled"], true);
        assert_eq!(config["sinks"]["notecraft"]["enabled"], true);
        assert!(
            config.get("enabled_sinks").is_none(),
            "no legacy key on the wire"
        );
        assert_eq!(
            config["audio"]["silence_hold_ms"], 1500,
            "untouched fields keep their values"
        );

        // The daemon answers with the effective config: the draft is rebuilt from it.
        state.on_saved(Ok(config));
        assert!(matches!(state.save, SaveState::Saved));
        assert!(!state.is_dirty());
        assert_eq!(state.draft.sink, "anchor");
    }

    #[test]
    fn a_rejected_save_keeps_the_edits_and_shows_the_error() {
        let (tx, _rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        state.draft.silence_hold_ms.replace_text("900");
        state.request_save();
        state.on_saved(Err("audio.silence_hold_ms: must be >= 0".into()));
        assert_eq!(
            state.save,
            SaveState::Failed("Couldn't save — audio.silence_hold_ms: must be >= 0".into())
        );
        assert_eq!(state.draft.silence_hold_ms.text, "900", "edits survive");
        assert!(state.is_dirty());
        assert_eq!(
            state.loaded.as_ref().unwrap()["audio"]["silence_hold_ms"],
            1500
        );

        // Editing clears the failure message.
        state.edited();
        assert_eq!(state.save, SaveState::Idle);
    }

    #[test]
    fn invalid_fields_never_reach_the_daemon() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        state.draft.max_seconds.replace_text("0");
        state.request_save();
        assert!(rx.try_recv().is_err(), "no job sent");
        assert!(state.error_for(Field::MaxSeconds).is_some());
        assert_eq!(state.field_errors.len(), 1);
        assert!(matches!(state.save, SaveState::Idle));

        // Fixing the field and saving again clears the error and sends.
        state.draft.max_seconds.replace_text("120");
        state.edited();
        assert!(state.error_for(Field::MaxSeconds).is_none());
        state.request_save();
        assert!(matches!(rx.try_recv(), Ok(Job::Save(_))));
    }

    #[test]
    fn adding_an_app_from_the_chooser_closes_it_and_blocks_saving_until_filled() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        state.open_add();
        assert!(state.add_open);
        state.add_sink("webhook");
        assert!(!state.add_open, "picking a type closes the chooser");
        let ids: Vec<&str> = state
            .draft
            .sinks
            .iter()
            .map(|instance| instance.id.as_str())
            .collect();
        assert_eq!(ids, ["notecraft", "anchor", "webhook"]);
        assert_eq!(
            state.draft.sink, "notecraft",
            "an added app does not steal the default"
        );
        // The webhook URL is required and starts empty: Save reports it and sends nothing.
        state.request_save();
        assert!(rx.try_recv().is_err());
        assert_eq!(
            state.sink_field_error("webhook", "url"),
            Some("URL is required.")
        );
        assert_eq!(state.sink_field_error("webhook", "timeout_s"), None);
        // Filling it in (any edit clears the message) and saving sends.
        assert!(state
            .draft
            .set_field_text("webhook", "url", "https://example.test/hook"));
        state.edited();
        assert_eq!(state.sink_field_error("webhook", "url"), None);
        state.request_save();
        let Job::Save(config) = rx.try_recv().expect("a save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["sinks"]["webhook"]["type"], "webhook");
        assert_eq!(config["sinks"]["webhook"]["label"], "Webhook");
        assert_eq!(config["sinks"]["webhook"]["enabled"], true);
        assert_eq!(
            config["sinks"]["webhook"]["url"],
            "https://example.test/hook"
        );
    }

    #[test]
    fn removing_and_default_choices_go_through_the_state() {
        let (tx, _rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        state.remove_sink("notecraft");
        assert_eq!(
            state.draft.sink, "anchor",
            "the next enabled app becomes the default"
        );
        assert_eq!(state.draft.sinks.len(), 1);
        assert!(state.is_dirty());
        state.choose_default("anchor");
        state.set_sink_enabled("anchor", false);
        assert!(
            state.draft.sink_enabled("anchor"),
            "the default can't be switched off"
        );
        state.remove_sink("anchor");
        assert!(state.draft.sinks.is_empty());
        assert_eq!(
            state.sinks_error(),
            None,
            "errors appear on the next save attempt"
        );
        state.request_save();
        assert_eq!(state.sinks_error(), Some("Add at least one notes app."));
    }

    #[test]
    fn load_failure_is_kept_and_reload_clears_it() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.request_reload();
        assert!(state.loading);
        assert!(matches!(rx.try_recv(), Ok(Job::Reload)));
        state.on_loaded(Err("daemon not running".into()));
        assert!(!state.loading);
        assert_eq!(state.load_error.as_deref(), Some("daemon not running"));

        state.request_reload();
        assert!(state.loading);
        assert!(
            state.load_error.is_none(),
            "retrying clears the old message"
        );
        state.on_loaded(Ok(bundle()));
        assert!(state.load_error.is_none());
        assert!(state.loaded.is_some());
        assert!(!state.is_dirty());
    }
}
