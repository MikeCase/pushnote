//! Settings window state: the loaded config, the draft form, save/load status and the daemon
//! status shown in the header.

use std::sync::mpsc::Sender;

use serde_json::Value;

use crate::config_model::{Draft, Field};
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
            Pane::Apps => "Where saved notes go, and which apps the preview can offer.",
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
    pub field_errors: Vec<(Field, String)>,
}

impl State {
    pub fn new(jobs: Sender<Job>) -> Self {
        Self {
            jobs,
            pane: Pane::Apps,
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

    pub fn error_for(&self, field: Field) -> Option<&str> {
        self.field_errors
            .iter()
            .find(|(candidate, _)| *candidate == field)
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

    pub fn set_sink_enabled(&mut self, sink: &str, on: bool) {
        self.draft.set_enabled(sink, on);
        self.edited();
    }

    pub fn choose_default(&mut self, sink: &str) {
        self.draft.choose_default(sink);
        self.edited();
    }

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
    }

    pub fn request_reload(&mut self) {
        if self.loading {
            return;
        }
        self.loading = true;
        self.load_error = None;
        self.field_errors.clear();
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
    use serde_json::json;

    fn bundle() -> ConfigBundle {
        ConfigBundle {
            config: json!({
                "sink": "notecraft",
                "enabled_sinks": ["notecraft", "anchor"],
                "audio": {"source": "", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "startup_skip_s": 0.6},
                "stt": {"model": "small", "device": "cuda", "compute_type": "float16", "language": "en"},
                "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
                "outbox": {"poll_seconds": 2.0, "backoff_s": [5, 15]},
                "sinks": {
                    "markdown": {"dir": "~/notes/daily"},
                    "notecraft": {"notebook": "Pushnote", "section": "Daily", "notebooks": "", "page_format": "cmgfm"},
                    "anchor": {"base_url": "http://localhost:3240", "token_file": "~/.anchor.token", "tag": "voice", "timeout_s": 10.0}
                }
            }),
            meta: Meta::default(),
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
        state.draft.anchor_tag.replace_text("work");
        assert!(state.is_dirty());
        state.request_save();
        assert!(matches!(state.save, SaveState::Saving));
        let Job::Save(config) = rx.try_recv().expect("a save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["sink"], "anchor");
        assert_eq!(config["sinks"]["anchor"]["tag"], "work");
        assert_eq!(config["enabled_sinks"], json!(["notecraft", "anchor"]));
        assert_eq!(config["audio"]["silence_hold_ms"], 1500, "untouched fields keep their values");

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
        assert_eq!(state.loaded.as_ref().unwrap()["audio"]["silence_hold_ms"], 1500);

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
        assert!(state.load_error.is_none(), "retrying clears the old message");
        state.on_loaded(Ok(bundle()));
        assert!(state.load_error.is_none());
        assert!(state.loaded.is_some());
        assert!(!state.is_dirty());
    }
}
