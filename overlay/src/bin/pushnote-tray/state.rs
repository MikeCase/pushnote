//! Settings window state: the loaded config, the draft form, save/load status and the daemon
//! status shown in the header.

use std::sync::mpsc::Sender;

use serde_json::Value;

use crate::config_model::{
    snap_speech_threshold, speech_threshold_slider_value, Draft, Field, Problem,
    SPEECH_THRESHOLD_MAX, SPEECH_THRESHOLD_MIN, SPEECH_THRESHOLD_STEP,
};
use crate::hotkey;
use crate::model::{
    selected_model_status, version_label, ConfigBundle, DaemonStatus, DownloadJob, DownloadState,
    HotkeyStatus, InstallResult, Meta, ModelStatus, SttModels, UpdateInfo,
};

/// Work for the background thread that owns the daemon socket.
pub enum Job {
    /// Tray click or "Settings…": load the config unless the window is already open, then open it.
    OpenSettings,
    /// The tray's "Update available" item: open Settings on the Updates pane.
    OpenSettingsUpdate,
    Reload,
    Save(Value),
    Retry,
    /// Ask the daemon which Whisper models are cached (`stt.models`).
    FetchSttModels,
    /// Start downloading `model` into the daemon's cache (`stt.download`).
    DownloadModel(String),
    /// Ask the daemon to check GitHub Releases now (`update.check`).
    CheckUpdate,
    /// Ask the daemon to download (and on Windows start) the pending update (`update.install`).
    InstallUpdate,
    /// The global shortcut was pressed: send `{"cmd":"toggle"}` to the daemon.
    Toggle,
    /// The X11 shortcut listener's grab state changed.
    HotkeyStatus(HotkeyStatus),
}

/// The settings window's sidebar sections.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pane {
    Apps,
    Hotkey,
    Audio,
    Stt,
    Preview,
    Updates,
}

impl Pane {
    pub const ALL: [Pane; 6] = [
        Pane::Apps,
        Pane::Hotkey,
        Pane::Audio,
        Pane::Stt,
        Pane::Preview,
        Pane::Updates,
    ];

    pub fn key(self) -> &'static str {
        match self {
            Pane::Apps => "apps",
            Pane::Hotkey => "hotkey",
            Pane::Audio => "audio",
            Pane::Stt => "stt",
            Pane::Preview => "preview",
            Pane::Updates => "updates",
        }
    }

    pub fn title(self) -> &'static str {
        match self {
            Pane::Apps => "Notes apps",
            Pane::Hotkey => "Hotkey",
            Pane::Audio => "Audio",
            Pane::Stt => "Speech to text",
            Pane::Preview => "Preview & outbox",
            Pane::Updates => "Updates",
        }
    }

    pub fn blurb(self) -> &'static str {
        match self {
            Pane::Apps => "Where notes go, and which apps the preview can offer.",
            Pane::Hotkey => "The global shortcut that starts, stops and cancels a recording.",
            Pane::Audio => "How pushnote listens to your microphone.",
            Pane::Stt => "The Whisper model that turns recordings into text.",
            Pane::Preview => "How transcripts are confirmed, and how failed saves are retried.",
            Pane::Updates => "Check GitHub Releases for a newer Pushnote.",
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

/// The Hotkey pane's "Record shortcut" capture.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct HotkeyCapture {
    pub active: bool,
    /// Why the last key wasn't accepted ("Include Ctrl, Alt, Shift or Meta."), if it wasn't.
    pub hint: Option<String>,
}

/// The Speech to text pane's model cache and download state, filled by the worker.
#[derive(Clone, Debug, Default)]
pub struct SttState {
    /// The last `stt.models` reply.
    pub data: Option<SttModels>,
    /// Why the last `stt.models` check failed, if it did.
    pub fetch_error: Option<String>,
    /// Why the last `stt.download` request was refused or failed, if it was.
    pub download_error: Option<String>,
    /// Model id of a download request the worker hasn't answered yet.
    pub requesting: Option<String>,
}

/// The Updates pane's state: the last GitHub-release check, any manual check or install in
/// flight, and what that install reported.
#[derive(Clone, Debug, Default)]
pub struct UpdateState {
    /// The latest check result: from the daemon's status poll or a manual `update.check`.
    pub result: Option<Result<UpdateInfo, String>>,
    /// The `update` object last seen in a daemon status reply, so a poll only replaces the
    /// result when the daemon's own answer changed (a manual check isn't overwritten by an
    /// older status object).
    pub from_status: Option<Result<UpdateInfo, String>>,
    /// True while an `update.check` request is in flight.
    pub checking: bool,
    /// True while an `update.install` request is in flight.
    pub installing: bool,
    /// The last `update.install` reply, or why it failed, for the current release.
    pub install: Option<Result<InstallResult, String>>,
    /// The user copied the install command (the Copy button reads "Copied").
    pub copied: bool,
    /// Why the release page couldn't be opened, if it couldn't.
    pub link_error: Option<String>,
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
    pub stt: SttState,
    pub updates: UpdateState,
    pub hotkey_capture: HotkeyCapture,
    /// The tray's global shortcut grab state, as last reported by the X11 listener.
    pub hotkey_status: HotkeyStatus,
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
            stt: SttState::default(),
            updates: UpdateState::default(),
            hotkey_capture: HotkeyCapture::default(),
            hotkey_status: HotkeyStatus::Unknown,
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

    // ---------------------------------------------------------------- speech threshold

    /// Set the speech threshold from the slider (snapped to the 10-unit step) or the keyboard.
    pub fn set_speech_threshold(&mut self, value: i64) {
        let value = snap_speech_threshold(value);
        let text = value.to_string();
        if self.draft.speech_threshold.text != text {
            self.draft.speech_threshold.replace_text(text);
            self.edited();
        }
    }

    /// Left/Right or Up/Down (one step) and Page Up/Page Down (ten steps) on the slider.
    pub fn nudge_speech_threshold(&mut self, delta: i32) {
        let current = speech_threshold_slider_value(&self.draft.speech_threshold.text);
        self.set_speech_threshold(current + i64::from(delta) * SPEECH_THRESHOLD_STEP);
    }

    /// Home/End on the slider: the bottom or the top of the range.
    pub fn limit_speech_threshold(&mut self, max: bool) {
        self.set_speech_threshold(if max {
            SPEECH_THRESHOLD_MAX
        } else {
            SPEECH_THRESHOLD_MIN
        });
    }

    // ---------------------------------------------------------------- speech models

    /// Switch panes; showing Speech to text asks the worker for fresh model cache state.
    pub fn show_pane(&mut self, pane: Pane) {
        self.cancel_hotkey_capture();
        self.pane = pane;
        if pane == Pane::Stt {
            self.request_stt_models();
        }
    }

    // ---------------------------------------------------------------- hotkey

    /// Start "Record shortcut": the next key chord with a modifier becomes the shortcut.
    pub fn start_hotkey_capture(&mut self) {
        self.hotkey_capture = HotkeyCapture {
            active: true,
            hint: None,
        };
    }

    pub fn cancel_hotkey_capture(&mut self) {
        self.hotkey_capture = HotkeyCapture::default();
    }

    /// The Record shortcut button: start capturing, or cancel while capturing.
    pub fn toggle_hotkey_capture(&mut self) {
        if self.hotkey_capture.active {
            self.cancel_hotkey_capture();
        } else {
            self.start_hotkey_capture();
        }
    }

    /// Clear: disable the shortcut (an empty accelerator).
    pub fn clear_hotkey(&mut self) {
        self.hotkey_capture = HotkeyCapture::default();
        if !self.draft.hotkey_toggle.text.is_empty() {
            self.draft.hotkey_toggle.replace_text("");
            self.edited();
        }
    }

    /// A key pressed while capturing. A chord needs at least one modifier; a bare key leaves a
    /// hint and keeps capturing.
    pub fn record_hotkey(&mut self, mods: hotkey::Mods, key: &str) {
        if !self.hotkey_capture.active {
            return;
        }
        if mods.is_empty() {
            self.hotkey_capture.hint = Some(hotkey::NEEDS_MODIFIER_HINT.to_owned());
            return;
        }
        match hotkey::format(mods, key) {
            Some(accelerator) => {
                self.draft.hotkey_toggle.replace_text(accelerator);
                self.hotkey_capture = HotkeyCapture::default();
                self.edited();
            }
            None => {
                self.hotkey_capture.hint =
                    Some("That key can't be used. Press another.".to_owned());
            }
        }
    }

    /// The X11 listener reported a new grab state.
    pub fn on_hotkey_status(&mut self, status: HotkeyStatus) {
        self.hotkey_status = status;
    }

    pub fn request_stt_models(&mut self) {
        let _ = self.jobs.send(Job::FetchSttModels);
    }

    /// The worker's answer to `stt.models`.
    pub fn on_stt_models(&mut self, result: Result<SttModels, String>) {
        match result {
            Ok(models) => {
                self.stt.data = Some(models);
                self.stt.fetch_error = None;
            }
            Err(error) => self.stt.fetch_error = Some(format!("Couldn't check models: {error}")),
        }
    }

    /// Whether a model's files are cached (or its download just finished).
    pub fn stt_cached(&self, id: &str) -> bool {
        self.stt
            .data
            .as_ref()
            .is_some_and(|data| data.is_cached(id))
    }

    /// The selected model's cache / download status.
    pub fn stt_status(&self, selected: &str) -> ModelStatus {
        selected_model_status(self.stt.data.as_ref(), selected)
    }

    /// The download job that is still running, if any.
    pub fn stt_active_job(&self) -> Option<&DownloadJob> {
        self.stt
            .data
            .as_ref()?
            .job
            .as_ref()
            .filter(|job| job.state == DownloadState::Downloading)
    }

    /// Whether the Download button is live for `selected`.
    pub fn stt_can_download(&self, selected: &str) -> bool {
        let selected = selected.trim();
        self.stt.data.is_some()
            && self.stt_status(selected) == ModelStatus::NotDownloaded
            && self.stt_active_job().is_none()
            && self.stt.requesting.is_none()
    }

    /// The Download button: ask the worker to fetch the selected model into the cache.
    pub fn request_download(&mut self, model: &str) {
        let model = model.trim();
        if !self.stt_can_download(model) {
            return;
        }
        self.stt.requesting = Some(model.to_owned());
        self.stt.download_error = None;
        let _ = self.jobs.send(Job::DownloadModel(model.to_owned()));
    }

    /// The worker's answer to `stt.download`: the accepted job, or why it couldn't start.
    pub fn on_download_result(&mut self, _model: &str, result: Result<DownloadJob, String>) {
        self.stt.requesting = None;
        match result {
            Ok(job) => {
                self.stt.download_error = None;
                if let Some(data) = self.stt.data.as_mut() {
                    if job.state == DownloadState::Done {
                        for entry in &mut data.models {
                            if entry.id == job.model {
                                entry.cached = true;
                            }
                        }
                    }
                    data.job = Some(job);
                }
            }
            Err(error) => self.stt.download_error = Some(error),
        }
    }

    // ---------------------------------------------------------------- updates

    /// The version the daemon reports for itself (`v0.2.2`), falling back to the last check's
    /// current version, then "unknown".
    pub fn current_version(&self) -> String {
        let meta = self.meta.version.trim();
        if !meta.is_empty() {
            return version_label(meta);
        }
        if let Some(info) = self.update_info()
            && !info.current.is_empty()
        {
            return version_label(&info.current);
        }
        version_label("")
    }

    /// The last successful update check, if there is one.
    pub fn update_info(&self) -> Option<&UpdateInfo> {
        self.updates.result.as_ref()?.as_ref().ok()
    }

    /// Whether the last successful check found a newer release.
    pub fn update_available(&self) -> bool {
        self.update_info().is_some_and(|info| info.has_update)
    }

    /// The Check for updates button: ask the worker to run `update.check`.
    pub fn request_update_check(&mut self) {
        if self.updates.checking || self.updates.installing {
            return;
        }
        self.updates.checking = true;
        let _ = self.jobs.send(Job::CheckUpdate);
    }

    /// The worker's answer to `update.check`: the check result or why it failed.
    pub fn on_update_result(&mut self, result: Result<UpdateInfo, String>) {
        self.updates.checking = false;
        self.updates.link_error = None;
        self.adopt_update(result);
    }

    /// The Install / Download update button: ask the worker to run `update.install`.
    pub fn request_install(&mut self) {
        if self.updates.installing || !self.update_available() {
            return;
        }
        // One download per release: once the installer started or the package is saved, the
        // button stays off until a check finds a different release.
        if matches!(self.updates.install, Some(Ok(_))) {
            return;
        }
        self.updates.installing = true;
        self.updates.install = None;
        self.updates.copied = false;
        self.updates.link_error = None;
        let _ = self.jobs.send(Job::InstallUpdate);
    }

    /// The worker's answer to `update.install`: the started installer / saved package, or why
    /// it failed.
    pub fn on_install_result(&mut self, result: Result<InstallResult, String>) {
        self.updates.installing = false;
        self.updates.copied = false;
        self.updates.install = Some(result);
    }

    /// The Copy button on the Linux install command.
    pub fn mark_install_copied(&mut self) {
        self.updates.copied = true;
    }

    /// Why the release page couldn't be opened (a successful open clears it).
    pub fn set_update_link_error(&mut self, message: Option<String>) {
        self.updates.link_error = message;
    }

    /// Show `result` as the current check result. A different release (or a new release
    /// state) drops the previous install output, which belonged to the old version.
    fn adopt_update(&mut self, result: Result<UpdateInfo, String>) {
        if let Ok(new) = &result {
            let same_release = matches!(
                &self.updates.result,
                Some(Ok(old))
                    if old.latest == new.latest
                        && old.has_update == new.has_update
                        && old.pending == new.pending
            );
            if !same_release && !self.updates.installing {
                self.updates.install = None;
                self.updates.copied = false;
            }
        }
        self.updates.result = Some(result);
    }

    // ---------------------------------------------------------------- daemon events

    pub fn on_status(&mut self, status: DaemonStatus) {
        // The status poll carries the daemon's last update check. Adopt it only when the
        // daemon's own answer changed, so a fresh manual check isn't replaced by an older
        // status object, and ignore it while a manual check is in flight.
        match status.update.clone() {
            Some(update) => {
                if self.updates.from_status.as_ref() != Some(&update) {
                    self.updates.from_status = Some(update.clone());
                    if !self.updates.checking {
                        self.adopt_update(update);
                    }
                }
            }
            None => self.updates.from_status = None,
        }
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
        self.stt.requesting = None;
        self.stt.fetch_error = None;
        self.stt.download_error = None;
        self.hotkey_capture = HotkeyCapture::default();
    }

    pub fn request_reload(&mut self) {
        if self.loading {
            return;
        }
        self.cancel_hotkey_capture();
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
        self.cancel_hotkey_capture();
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
                "audio": {"source": "", "speech_threshold": 350, "silence_hold_ms": 1500, "max_seconds": 300, "keep_audio": false, "keep_dir": "~/.local/share/pushnote/audio", "startup_skip_s": 0.6},
                "stt": {"model": "small", "device": "cuda", "compute_type": "float16", "language": "en"},
                "preview": {"mode": "overlay", "timeout_s": 30.0, "overlay_bin": ""},
                "hotkey": {"toggle": "Ctrl+Alt+N"},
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

    fn stt_reply(job: Option<&str>, cached_medium: bool) -> SttModels {
        let job = job.unwrap_or("null");
        SttModels::from_reply(&json!({
            "ok": true,
            "models": [
                {"id": "large-v3-turbo", "cached": true},
                {"id": "medium", "cached": cached_medium},
            ],
            "job": serde_json::from_str::<Value>(job).unwrap(),
            "download_dir": "/home/me/.cache/huggingface/hub",
        }))
        .expect("stt reply")
    }

    #[test]
    fn speech_threshold_moves_through_the_slider_and_marks_dirty() {
        let (tx, _rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        assert!(!state.is_dirty());
        state.set_speech_threshold(350);
        assert_eq!(state.draft.speech_threshold.text, "350");
        assert!(!state.is_dirty(), "same value is not an edit");

        state.set_speech_threshold(1207);
        assert_eq!(
            state.draft.speech_threshold.text, "1210",
            "snapped to the step"
        );
        assert!(state.is_dirty());

        state.nudge_speech_threshold(1);
        assert_eq!(state.draft.speech_threshold.text, "1220");
        state.nudge_speech_threshold(-3);
        assert_eq!(state.draft.speech_threshold.text, "1190");
        state.limit_speech_threshold(true);
        assert_eq!(state.draft.speech_threshold.text, "2000");
        state.nudge_speech_threshold(1);
        assert_eq!(
            state.draft.speech_threshold.text, "2000",
            "clamped at the top"
        );
        state.limit_speech_threshold(false);
        assert_eq!(state.draft.speech_threshold.text, "0");
        state.nudge_speech_threshold(-1);
        assert_eq!(state.draft.speech_threshold.text, "0", "clamped at zero");

        // An out-of-range or unreadable field still moves sensibly from the slider.
        state.draft.speech_threshold.replace_text("9999");
        state.nudge_speech_threshold(-1);
        assert_eq!(state.draft.speech_threshold.text, "1990");
        state.draft.speech_threshold.replace_text("soon");
        state.nudge_speech_threshold(1);
        assert_eq!(
            state.draft.speech_threshold.text, "360",
            "an invalid field steps from the default"
        );

        // The saved payload carries the new integer.
        state.set_speech_threshold(640);
        state.draft.keep_audio = true;
        state.draft.keep_dir.replace_text("~/Recordings/pushnote");
        state.request_save();
        let Job::Save(config) = _rx.try_recv().expect("save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["audio"]["speech_threshold"], 640);
        assert_eq!(config["audio"]["keep_audio"], true);
        assert_eq!(config["audio"]["keep_dir"], "~/Recordings/pushnote");
    }

    #[test]
    fn stt_models_flow_tracks_cache_and_downloads() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        // Selecting the STT pane asks the worker for the cache list.
        state.show_pane(Pane::Stt);
        assert!(matches!(rx.try_recv(), Ok(Job::FetchSttModels)));

        state.on_stt_models(Ok(stt_reply(None, false)));
        assert_eq!(state.stt_status("large-v3-turbo"), ModelStatus::Downloaded);
        assert_eq!(state.stt_status("medium"), ModelStatus::NotDownloaded);
        assert_eq!(state.stt_status("custom-tiny"), ModelStatus::NotDownloaded);
        assert!(state.stt_cached("large-v3-turbo"));
        assert!(!state.stt_cached("medium"));
        assert!(state.stt_can_download("medium"));
        assert!(
            !state.stt_can_download("large-v3-turbo"),
            "cached models need no download"
        );
        assert!(
            !state.stt_can_download(""),
            "an empty model can't be downloaded"
        );

        // Clicking Download sends the job once and blocks a second press while it is in flight.
        state.request_download("medium");
        let Job::DownloadModel(model) = rx.try_recv().expect("download job") else {
            panic!("expected a DownloadModel job");
        };
        assert_eq!(model, "medium");
        assert_eq!(state.stt.requesting.as_deref(), Some("medium"));
        assert!(!state.stt_can_download("medium"), "no double click");
        state.request_download("medium");
        assert!(rx.try_recv().is_err(), "still only one request");

        // The daemon accepts: downloading starts; polling brings the same state back.
        state.on_download_result(
            "medium",
            Ok(DownloadJob {
                model: "medium".into(),
                state: DownloadState::Downloading,
                error: None,
            }),
        );
        assert_eq!(state.stt.requesting, None);
        assert_eq!(state.stt_status("medium"), ModelStatus::Downloading);
        assert_eq!(
            state.stt_status("custom-tiny"),
            ModelStatus::NotDownloaded,
            "switching models while a download runs keeps each status straight"
        );
        assert!(
            !state.stt_can_download("custom-tiny"),
            "one download at a time"
        );
        assert_eq!(
            state.stt_active_job().map(|job| job.model.as_str()),
            Some("medium")
        );

        // An already-running refusal is shown without losing the model list.
        state.on_download_result(
            "custom-tiny",
            Err("a download is already running (medium)".into()),
        );
        assert_eq!(
            state.stt.download_error.as_deref(),
            Some("a download is already running (medium)")
        );
        state.on_stt_models(Ok(stt_reply(
            Some(r#"{"model": "medium", "state": "downloading", "error": null}"#),
            false,
        )));
        assert_eq!(
            state.stt.download_error.as_deref(),
            Some("a download is already running (medium)"),
            "a good cache check doesn't wipe the last download refusal"
        );

        // The job finishes: the poll shows the model cached and no job running.
        state.on_stt_models(Ok(stt_reply(
            Some(r#"{"model": "medium", "state": "done", "error": null}"#),
            true,
        )));
        assert_eq!(state.stt_status("medium"), ModelStatus::Downloaded);
        assert!(state.stt_active_job().is_none());
        assert!(state.stt_can_download("custom-tiny"));

        // A failed job re-enables the Download button and keeps the message.
        state.on_stt_models(Ok(stt_reply(
            Some(r#"{"model": "custom-tiny", "state": "error", "error": "read timed out"}"#),
            true,
        )));
        assert_eq!(state.stt_status("custom-tiny"), ModelStatus::NotDownloaded);
        assert!(state.stt_can_download("custom-tiny"));
        let job = state.stt.data.as_ref().unwrap().job.clone().unwrap();
        assert_eq!(job.state, DownloadState::Error);
        assert_eq!(job.error.as_deref(), Some("read timed out"));

        // A refused download call itself reports the error; the next request clears it.
        state.on_download_result("custom-tiny", Err("daemon not running".into()));
        assert_eq!(
            state.stt.download_error.as_deref(),
            Some("daemon not running")
        );
        state.request_download("custom-tiny");
        assert_eq!(state.stt.download_error, None);
        assert!(matches!(rx.try_recv(), Ok(Job::DownloadModel(_))));
        state.on_download_result("custom-tiny", Err("still refused".into()));
        assert_eq!(state.stt.download_error.as_deref(), Some("still refused"));

        // A failed cache check is reported but keeps the data we already have.
        state.on_stt_models(Err("daemon not running".into()));
        assert_eq!(
            state.stt.fetch_error.as_deref(),
            Some("Couldn't check models: daemon not running")
        );
        assert_eq!(state.stt_status("large-v3-turbo"), ModelStatus::Downloaded);
        state.on_stt_models(Ok(stt_reply(None, true)));
        assert_eq!(state.stt.fetch_error, None);

        // Reloading config clears transient messages but keeps the cache list.
        state.on_loaded(Ok(bundle()));
        assert_eq!(state.stt.download_error, None);
        assert!(state.stt.data.is_some());
    }

    #[test]
    fn hotkey_capture_records_chords_clears_and_validates() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        assert_eq!(state.draft.hotkey_toggle.text, "Ctrl+Alt+N");
        assert!(!state.is_dirty());

        // A bare key shows the hint and keeps capturing without touching the draft.
        state.start_hotkey_capture();
        assert!(state.hotkey_capture.active);
        state.record_hotkey(hotkey::Mods::default(), "N");
        assert!(state.hotkey_capture.active);
        assert_eq!(
            state.hotkey_capture.hint.as_deref(),
            Some(hotkey::NEEDS_MODIFIER_HINT)
        );
        assert_eq!(state.draft.hotkey_toggle.text, "Ctrl+Alt+N");

        // A chord replaces the shortcut, ends capture and marks the draft dirty.
        state.record_hotkey(
            hotkey::Mods {
                ctrl: false,
                alt: true,
                shift: true,
                meta: false,
            },
            "F9",
        );
        assert!(!state.hotkey_capture.active);
        assert_eq!(state.hotkey_capture.hint, None);
        assert_eq!(state.draft.hotkey_toggle.text, "Alt+Shift+F9");
        assert!(state.is_dirty());

        // Record the default Meta+Alt+N chord: stored canonically, not reordered.
        state.start_hotkey_capture();
        state.record_hotkey(
            hotkey::Mods {
                ctrl: false,
                alt: true,
                shift: false,
                meta: true,
            },
            "N",
        );
        assert_eq!(state.draft.hotkey_toggle.text, "Meta+Alt+N");
        state.start_hotkey_capture();
        state.record_hotkey(
            hotkey::Mods {
                ctrl: true,
                alt: false,
                shift: true,
                meta: false,
            },
            "N",
        );
        assert_eq!(state.draft.hotkey_toggle.text, "Ctrl+Shift+N");

        // Save sends hotkey.toggle (and keeps other hotkey keys from the base config).
        state.request_save();
        let Job::Save(config) = rx.try_recv().expect("save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["hotkey"]["toggle"], "Ctrl+Shift+N");
        state.on_saved(Ok(config));
        assert!(!state.is_dirty());

        // The Record button toggles capture; switching panes or saving cancels it.
        state.toggle_hotkey_capture();
        assert!(state.hotkey_capture.active);
        state.toggle_hotkey_capture();
        assert!(!state.hotkey_capture.active);
        state.start_hotkey_capture();
        state.show_pane(Pane::Audio);
        assert!(!state.hotkey_capture.active);
        state.start_hotkey_capture();
        state.request_save();
        assert!(!state.hotkey_capture.active);

        // Clear disables the shortcut; saving sends an empty string.
        state.clear_hotkey();
        assert_eq!(state.draft.hotkey_toggle.text, "");
        assert!(state.is_dirty());
        state.request_save();
        let Job::Save(config) = rx.try_recv().expect("save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["hotkey"]["toggle"], "");
        state.on_saved(Ok(config));
        assert_eq!(state.draft.hotkey_toggle.text, "");
        assert!(!state.is_dirty());

        // An invalid value blocks the save and names the field.
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        state.draft.hotkey_toggle.replace_text("Ctrl+Nope");
        state.request_save();
        assert_eq!(state.error_for(Field::Hotkey), Some(hotkey::HOTKEY_HINT));
        assert!(rx.try_recv().is_err(), "nothing sent");

        // The listener's status passes through to the pane and tray.
        state.on_hotkey_status(HotkeyStatus::Unavailable("taken".into()));
        assert!(state.hotkey_status.is_unavailable());
        state.on_hotkey_status(HotkeyStatus::Active("Ctrl+Alt+N".into()));
        assert_eq!(
            state.hotkey_status,
            HotkeyStatus::Active("Ctrl+Alt+N".into())
        );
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

    fn update_info(has_update: bool, latest: &str) -> UpdateInfo {
        UpdateInfo {
            current: "0.2.2".into(),
            latest: latest.into(),
            has_update,
            pending: false,
            release_url: "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3".into(),
            checked_at: "2026-12-23T14:05:07-06:00".into(),
        }
    }

    fn status_with(update: Option<Result<UpdateInfo, String>>) -> DaemonStatus {
        DaemonStatus {
            reachable: true,
            state: "idle".into(),
            pending: 0,
            failed: 0,
            update,
        }
    }

    fn update_err(state: &State) -> Option<&str> {
        state
            .updates
            .result
            .as_ref()?
            .as_ref()
            .err()
            .map(String::as_str)
    }

    #[test]
    fn update_check_flows_from_status_and_manual_checks() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        assert_eq!(state.current_version(), "unknown");
        assert!(state.update_info().is_none());
        assert!(!state.update_available());
        assert!(!state.updates.checking);

        // A status poll carrying the daemon's last check fills the pane.
        state.on_status(status_with(Some(Ok(update_info(true, "v0.2.3")))));
        assert!(state.update_available());
        assert_eq!(state.update_info().unwrap().latest, "v0.2.3");
        assert_eq!(
            state.current_version(),
            "v0.2.2",
            "falls back to the check's current version"
        );
        state.meta = Meta::from_value(&json!({"version": "0.2.2"}));
        assert_eq!(state.current_version(), "v0.2.2", "meta.version wins");

        // The Check button sends one job and blocks a second press while it is in flight.
        state.request_update_check();
        assert!(state.updates.checking);
        assert!(matches!(rx.try_recv(), Ok(Job::CheckUpdate)));
        state.request_update_check();
        assert!(rx.try_recv().is_err(), "no double click");

        // The reply arrives: the daemon says we're up to date.
        state.on_update_result(Ok(update_info(false, "v0.2.3")));
        assert!(!state.updates.checking);
        assert!(!state.update_available());
        assert_eq!(update_err(&state), None);

        // The next status poll still carries the daemon's older "update available" object; it
        // hasn't changed since it was last seen, so the fresh reply stands.
        state.on_status(status_with(Some(Ok(update_info(true, "v0.2.3")))));
        assert!(
            !state.update_available(),
            "an unchanged status object is not re-adopted"
        );
        assert_eq!(state.update_info().unwrap().latest, "v0.2.3");

        // The daemon's own answer changes (for example the daily check): adopt it.
        state.on_status(status_with(Some(Ok(update_info(true, "v0.2.4")))));
        assert_eq!(state.update_info().unwrap().latest, "v0.2.4");

        // A failed status check shows its error without losing what we knew.
        state.on_status(status_with(Some(Err("network error: timed out".into()))));
        assert_eq!(update_err(&state), Some("network error: timed out"));
        assert!(!state.update_available());
        // A daemon that doesn't report updates leaves the last result alone.
        state.on_update_result(Ok(update_info(true, "v0.2.4")));
        state.on_status(status_with(None));
        assert!(state.update_available());

        // A failed manual check reports the error and re-enables the button.
        state.request_update_check();
        let _ = rx.try_recv();
        state.on_update_result(Err("daemon not running".into()));
        assert!(!state.updates.checking);
        assert_eq!(update_err(&state), Some("daemon not running"));
        assert!(!state.update_available());
        // A check can't start while an install is in flight.
        state.updates.installing = true;
        state.request_update_check();
        assert!(!state.updates.checking);
        assert!(rx.try_recv().is_err());
    }

    #[test]
    fn install_requests_follow_the_available_update_and_show_the_reply() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));

        // No update: nothing to install.
        state.request_install();
        assert!(rx.try_recv().is_err());
        assert!(!state.updates.installing);

        state.on_status(status_with(Some(Ok(update_info(true, "v0.2.3")))));
        state.request_install();
        assert!(state.updates.installing);
        assert!(matches!(rx.try_recv(), Ok(Job::InstallUpdate)));
        state.request_install();
        assert!(rx.try_recv().is_err(), "no double click while downloading");

        // A failed install is shown inline and lets the user try again.
        state.on_install_result(Err("download failed: read timed out".into()));
        assert!(!state.updates.installing);
        assert_eq!(
            state.updates.install,
            Some(Err("download failed: read timed out".into()))
        );
        state.request_install();
        assert!(matches!(rx.try_recv(), Ok(Job::InstallUpdate)), "retry allowed");

        // Linux-style reply: the saved package and the command to install it.
        let result = InstallResult {
            version: "v0.2.3".into(),
            installing: false,
            downloaded: true,
            path: "/home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
            command: "sudo apt install /home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
        };
        state.on_install_result(Ok(result.clone()));
        assert!(!state.updates.installing);
        assert_eq!(state.updates.install, Some(Ok(result)));
        state.mark_install_copied();
        assert!(state.updates.copied);

        // A finished install isn't requested again for the same release.
        state.request_install();
        assert!(rx.try_recv().is_err());
        // A new check for the same release keeps the install output.
        state.on_update_result(Ok(update_info(true, "v0.2.3")));
        assert!(matches!(state.updates.install, Some(Ok(_))));
        // A different release clears it.
        state.on_update_result(Ok(update_info(true, "v0.2.4")));
        assert!(state.updates.install.is_none());
        assert!(!state.updates.copied);

        // Opening the release page: a failure is kept, a new check clears it.
        state.set_update_link_error(Some("Couldn't open the release page: not a valid link".into()));
        assert!(state.updates.link_error.is_some());
        state.on_update_result(Ok(update_info(true, "v0.2.4")));
        assert!(state.updates.link_error.is_none());
        state.set_update_link_error(Some("boom".into()));
        state.set_update_link_error(None);
        assert!(state.updates.link_error.is_none());
    }

    #[test]
    fn pending_release_is_not_installable_until_its_assets_arrive() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));

        let mut pending = update_info(false, "v0.2.5");
        pending.pending = true;
        state.on_status(status_with(Some(Ok(pending.clone()))));
        let info = state.update_info().expect("check result");
        assert!(info.pending && !info.has_update);
        assert!(
            !state.update_available(),
            "a pending release is not an available update"
        );
        state.request_install();
        assert!(rx.try_recv().is_err(), "nothing to install while pending");

        // The next check finds the platform's assets: now it is installable.
        state.on_update_result(Ok(update_info(true, "v0.2.5")));
        assert!(state.update_available());
        assert!(!state.update_info().unwrap().pending);
        state.request_install();
        assert!(matches!(rx.try_recv(), Ok(Job::InstallUpdate)));

        // Back to pending (for example after another manual check): the install state is
        // dropped because the release state changed.
        state.on_install_result(Err("release assets are not ready yet".into()));
        state.on_update_result(Ok(pending));
        assert!(!state.update_available());
        assert!(state.updates.install.is_none());
    }

    #[test]
    fn updates_auto_check_saves_reloads_and_stays_in_sync() {
        let (tx, rx) = std::sync::mpsc::channel();
        let mut state = State::new(tx);
        state.on_loaded(Ok(bundle()));
        assert!(state.draft.updates_auto_check, "defaults on");
        assert!(!state.is_dirty());

        state.draft.updates_auto_check = false;
        state.edited();
        assert!(state.is_dirty());
        state.request_save();
        let Job::Save(config) = rx.try_recv().expect("save job") else {
            panic!("expected a Save job");
        };
        assert_eq!(config["updates"], json!({"auto_check": false}));
        state.on_saved(Ok(config));
        assert!(!state.is_dirty());
        assert!(!state.draft.updates_auto_check, "draft follows the saved config");

        // Reload discards the edit and re-reads `updates.auto_check` from the daemon.
        state.draft.updates_auto_check = true;
        state.request_reload();
        assert!(matches!(rx.try_recv(), Ok(Job::Reload)));
        let mut bundle = bundle();
        bundle.config["updates"] = json!({"auto_check": false});
        state.on_loaded(Ok(bundle));
        assert!(!state.draft.updates_auto_check);
        assert!(!state.is_dirty());
    }
}
