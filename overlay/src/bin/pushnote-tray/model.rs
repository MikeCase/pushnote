//! Data shared by the tray, the settings window and the recording pill: what the daemon last
//! said, the metadata that describes its config, and how that turns into tray menu entries.

use rune::{TrayIcon, TrayItem};
use serde_json::{json, Value};

use crate::ipc;

/// What the daemon last told us. `reachable: false` means the socket didn't answer.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DaemonStatus {
    pub reachable: bool,
    pub state: String,
    pub pending: u32,
    pub failed: u32,
    /// The daemon's last GitHub-release check (`status.update`): `Some(Ok(..))` with what it
    /// found, `Some(Err(..))` when the check failed, `None` when the daemon doesn't report one
    /// (older daemons, or before the first check).
    pub update: Option<Result<UpdateInfo, String>>,
}

impl Default for DaemonStatus {
    fn default() -> Self {
        Self {
            reachable: false,
            state: String::new(),
            pending: 0,
            failed: 0,
            update: None,
        }
    }
}

impl DaemonStatus {
    /// Ask the daemon; any failure (no socket, timeout, bad reply) reads as "not running".
    pub fn fetch() -> Self {
        let Ok(reply) = ipc::status() else {
            return Self::default();
        };
        Self::from_reply(&reply).unwrap_or_default()
    }

    /// Parse a `status` reply; `None` when the daemon didn't answer `ok`.
    pub fn from_reply(reply: &Value) -> Option<Self> {
        if reply.get("ok").and_then(Value::as_bool) != Some(true) {
            return None;
        }
        let state = reply
            .get("state")
            .and_then(Value::as_str)
            .unwrap_or("idle")
            .trim()
            .to_owned();
        // `outbox` is absent in older daemons; treat that as an empty queue.
        let outbox = reply.get("outbox");
        let count = |key: &str| {
            outbox
                .and_then(|outbox| outbox.get(key))
                .and_then(Value::as_u64)
                .map(|n| n.min(u32::MAX as u64) as u32)
                .unwrap_or(0)
        };
        Some(Self {
            reachable: true,
            state,
            pending: count("pending"),
            failed: count("failed"),
            update: parse_update_status(reply.get("update")),
        })
    }

    pub fn recording(&self) -> bool {
        self.reachable && self.state.eq_ignore_ascii_case("recording")
    }

    /// "Idle", "Recording…", "Transcribing…", "Daemon not running", …
    pub fn state_text(&self) -> String {
        if !self.reachable {
            return "Daemon not running".into();
        }
        match self.state.as_str() {
            "" | "idle" => "Idle".into(),
            "recording" => "Recording…".into(),
            "transcribing" => "Transcribing…".into(),
            "reviewing" => "Reviewing…".into(),
            "saving" => "Saving…".into(),
            other => capitalize(other),
        }
    }

    /// The tray's status line: "Pushnote — Idle".
    pub fn summary(&self) -> String {
        format!("Pushnote — {}", self.state_text())
    }

    /// "2 notes queued", "1 note queued · 1 failed", … — `None` when the outbox is empty.
    pub fn queued_text(&self) -> Option<String> {
        if !self.reachable {
            return None;
        }
        match (self.pending, self.failed) {
            (0, 0) => None,
            (pending, 0) => Some(format!("{} queued", notes(pending))),
            (0, failed) => Some(format!("{} failed", notes(failed))),
            (pending, failed) => Some(format!("{} queued · {failed} failed", notes(pending))),
        }
    }

    /// The settings window's header pill.
    pub fn header_text(&self) -> String {
        if self.reachable {
            format!("Daemon · {}", self.state_text())
        } else {
            "Daemon not running".into()
        }
    }
}

// ---------------------------------------------------------------- updates

/// What a GitHub-release check found (`status.update` or an `update.check` reply).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct UpdateInfo {
    /// The version the daemon reports it is running, for example `0.2.2`.
    pub current: String,
    /// The latest release tag, for example `v0.2.3`.
    pub latest: String,
    pub has_update: bool,
    /// A newer tag exists, but this platform's release assets aren't published yet (the
    /// release is created before the Windows job uploads its files). Never installable.
    pub pending: bool,
    /// The release's GitHub page.
    pub release_url: String,
    /// When the daemon ran the check (ISO 8601 with its local offset), or empty.
    pub checked_at: String,
}

/// What `{"cmd":"update.install"}` reports back: on Windows the installer was started; on
/// Linux the package was downloaded, with the command to install it.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct InstallResult {
    /// The release tag being installed, for example `v0.2.3`.
    pub version: String,
    /// Windows: the installer is running (Pushnote will restart).
    pub installing: bool,
    /// Linux: the package was saved to `path`.
    pub downloaded: bool,
    pub path: String,
    /// Linux: the command to run in a terminal to install the saved package.
    pub command: String,
}

/// The optional `update` object from a `status` reply: `None` when it is missing, null or not
/// an object (older daemons), `Some(Ok(..))` for a check result, `Some(Err(..))` for a failed one.
pub fn parse_update_status(value: Option<&Value>) -> Option<Result<UpdateInfo, String>> {
    let value = value?;
    if !value.is_object() {
        return None;
    }
    match value.get("ok").and_then(Value::as_bool) {
        Some(true) => Some(Ok(update_info_from(value))),
        Some(false) => Some(Err(ipc::reply_error(
            value,
            "the daemon's last update check failed",
        ))),
        None => None,
    }
}

/// Parse an `update.check` reply: the fresh check result (fields at the top level), or the
/// daemon's reason it couldn't check.
pub fn check_from_reply(reply: &Value) -> Result<UpdateInfo, String> {
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(ipc::reply_error(
            reply,
            "the daemon couldn't check for updates",
        ));
    }
    Ok(update_info_from(reply))
}

fn update_info_from(value: &Value) -> UpdateInfo {
    UpdateInfo {
        current: text(value, "current"),
        latest: text(value, "latest"),
        has_update: value
            .get("has_update")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        pending: bool_field(value, "pending"),
        release_url: text(value, "release_url"),
        checked_at: text(value, "checked_at"),
    }
}

/// Parse an `update.install` reply: the started installer or the downloaded package, or the
/// daemon's reason it couldn't install. Missing fields stay empty, so older replies still parse.
pub fn install_from_reply(reply: &Value) -> Result<InstallResult, String> {
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(ipc::reply_error(
            reply,
            "the daemon couldn't install the update",
        ));
    }
    Ok(InstallResult {
        version: text(reply, "version"),
        installing: bool_field(reply, "installing"),
        downloaded: bool_field(reply, "downloaded"),
        path: text(reply, "path"),
        command: text(reply, "command"),
    })
}

fn bool_field(value: &Value, key: &str) -> bool {
    value.get(key).and_then(Value::as_bool).unwrap_or(false)
}

/// A version for display: `0.2.2` and `v0.2.2` both read `v0.2.2`; empty reads `unknown`.
pub fn version_label(raw: &str) -> String {
    let raw = raw.trim();
    if raw.is_empty() {
        "unknown".into()
    } else if raw.starts_with(['v', 'V']) {
        raw.to_owned()
    } else {
        format!("v{raw}")
    }
}

/// A daemon timestamp (`2026-12-23T14:05:07-06:00`) as `2026-12-23 14:05`, or as it came when
/// it isn't one. `None` when there is no timestamp.
pub fn checked_at_text(raw: &str) -> Option<String> {
    let raw = raw.trim();
    if raw.is_empty() {
        return None;
    }
    let bytes = raw.as_bytes();
    let iso = bytes.len() >= 16
        && bytes[..4].iter().all(u8::is_ascii_digit)
        && bytes[4] == b'-'
        && bytes[5..7].iter().all(u8::is_ascii_digit)
        && bytes[7] == b'-'
        && bytes[8..10].iter().all(u8::is_ascii_digit)
        && matches!(bytes[10], b'T' | b' ')
        && bytes[11..13].iter().all(u8::is_ascii_digit)
        && bytes[13] == b':'
        && bytes[14..16].iter().all(u8::is_ascii_digit);
    if iso {
        Some(format!("{} {}", &raw[..10], &raw[11..16]))
    } else {
        Some(raw.to_owned())
    }
}

/// The tray menu's callout when the daemon's last check found a newer release, for example
/// `Update available: v0.2.3…`.
pub fn update_menu_label(status: &DaemonStatus) -> Option<String> {
    let info = status.update.as_ref()?.as_ref().ok()?;
    if !info.has_update {
        return None;
    }
    if info.latest.is_empty() {
        Some("Update available…".into())
    } else {
        Some(format!("Update available: {}…", info.latest))
    }
}

fn notes(n: u32) -> String {
    if n == 1 {
        "1 note".into()
    } else {
        format!("{n} notes")
    }
}

fn capitalize(text: &str) -> String {
    let mut chars = text.chars();
    match chars.next() {
        Some(first) => first.to_uppercase().chain(chars).collect(),
        None => String::new(),
    }
}

/// `{"id": "...", "label": "..."}` from the daemon's metadata.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NamedId {
    pub id: String,
    pub label: String,
}

/// One option of a `choice` field: the value saved to the config, and the pill's text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FieldOption {
    pub value: String,
    pub label: String,
}

/// What a notes-app field holds, from `meta.sink_types[].fields[].type`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FieldKind {
    Text,
    Number,
    Bool,
    Choice(Vec<FieldOption>),
}

/// One field of a notes-app type: the daemon's schema for an instance setting.
#[derive(Clone, Debug, PartialEq)]
pub struct FieldSpec {
    pub key: String,
    pub label: String,
    pub kind: FieldKind,
    /// The value a new instance starts with (string, number or bool, matching `kind`).
    pub default: Value,
    pub required: bool,
    pub hint: Option<String>,
}

/// A notes-app type the daemon offers (built-in or plugin), with the fields an instance has.
#[derive(Clone, Debug, PartialEq)]
pub struct SinkType {
    pub id: String,
    pub label: String,
    pub description: String,
    pub fields: Vec<FieldSpec>,
}

/// The built-in types, used when the daemon's metadata doesn't list any (older daemons).
pub fn builtin_sink_types() -> Vec<SinkType> {
    let text =
        |key: &str, label: &str, default: &str, required: bool, hint: Option<&str>| FieldSpec {
            key: key.into(),
            label: label.into(),
            kind: FieldKind::Text,
            default: json!(default),
            required,
            hint: hint.map(str::to_owned),
        };
    let number = |key: &str, label: &str, default: f64| FieldSpec {
        key: key.into(),
        label: label.into(),
        kind: FieldKind::Number,
        default: json!(default),
        required: false,
        hint: None,
    };
    let choice = |key: &str, label: &str, default: &str, options: &[(&str, &str)]| FieldSpec {
        key: key.into(),
        label: label.into(),
        kind: FieldKind::Choice(
            options
                .iter()
                .map(|(value, text)| FieldOption {
                    value: (*value).into(),
                    label: (*text).into(),
                })
                .collect(),
        ),
        default: json!(default),
        required: false,
        hint: None,
    };
    vec![
        SinkType {
            id: "markdown".into(),
            label: "Markdown / Obsidian folder".into(),
            description: "Daily Markdown files in a folder — point it at an Obsidian vault/daily-notes folder or any folder.".into(),
            fields: vec![text("dir", "Folder", "~/notes/daily", true, Some("Point at an Obsidian daily-notes folder or any folder."))],
        },
        SinkType {
            id: "notecraft".into(),
            label: "Notecraft".into(),
            description: "A NoteCraft notebook with a Daily section and one page per day.".into(),
            fields: vec![
                text("notebook", "Notebook", "Pushnote", true, None),
                text("section", "Section", "Daily", true, None),
                text("notebooks", "Notebooks folder (optional)", "", false, Some("Empty = NoteCraft's default notebooks folder")),
                choice("page_format", "Page format", "cmgfm", &[("cmgfm", "Markdown (cmgfm)"), ("html", "HTML"), ("", "Notebook default")]),
            ],
        },
        SinkType {
            id: "anchor".into(),
            label: "Anchor".into(),
            description: "A self-hosted Anchor server: one rolling daily note tagged voice.".into(),
            fields: vec![
                text("base_url", "Server URL", "http://localhost:3240", true, None),
                text("token_file", "Token file", "~/.config/pushnote/anchor.token", true, None),
                text("tag", "Tag", "voice", true, None),
                number("timeout_s", "Timeout (s)", 10.0),
            ],
        },
        SinkType {
            id: "command".into(),
            label: "Command".into(),
            description: "Run your own program with the note JSON on stdin.".into(),
            fields: vec![
                text("command", "Command", "", true, Some("Executable and arguments, e.g. ~/bin/add-to-my-notes")),
                number("timeout_s", "Timeout (s)", 15.0),
            ],
        },
        SinkType {
            id: "webhook".into(),
            label: "Webhook".into(),
            description: "POST the note JSON to a URL (Google Apps Script, n8n, your own server).".into(),
            fields: vec![
                text("url", "URL", "", true, None),
                text("headers", "Headers (JSON, optional)", "", false, Some("{\"Authorization\":\"Bearer ...\"}")),
                number("timeout_s", "Timeout (s)", 10.0),
            ],
        },
    ]
}

/// What the daemon says about itself and the choices it offers for the config.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Meta {
    pub version: String,
    pub config_path: String,
    /// The notes-app types this daemon can file notes in; never empty (built-ins as fallback).
    pub sink_types: Vec<SinkType>,
    pub audio_sources: Vec<NamedId>,
    pub stt_models: Vec<String>,
    pub stt_devices: Vec<String>,
    pub stt_compute_types: Vec<String>,
    pub preview_modes: Vec<String>,
}

impl Meta {
    pub fn from_value(value: &Value) -> Self {
        let named = |key: &str| {
            value
                .get(key)
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|item| {
                            let id = item.get("id").and_then(Value::as_str)?.trim();
                            if id.is_empty() {
                                return None;
                            }
                            let label =
                                non_empty(item.get("label")).unwrap_or_else(|| id.to_owned());
                            Some(NamedId {
                                id: id.to_owned(),
                                label,
                            })
                        })
                        .collect::<Vec<_>>()
                })
                .unwrap_or_default()
        };
        let strings = |key: &str| {
            value
                .get(key)
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|item| item.as_str().map(str::trim))
                        .filter(|item| !item.is_empty())
                        .map(str::to_owned)
                        .collect::<Vec<_>>()
                })
                .unwrap_or_default()
        };
        let mut sink_types = parse_sink_types(value);
        if sink_types.is_empty() {
            sink_types = builtin_sink_types();
        }
        Self {
            version: text(value, "version"),
            config_path: text(value, "config_path"),
            sink_types,
            audio_sources: named("audio_sources"),
            stt_models: strings("stt_models"),
            stt_devices: strings("stt_devices"),
            stt_compute_types: strings("stt_compute_types"),
            preview_modes: strings("preview_modes"),
        }
    }
}

fn non_empty(value: Option<&Value>) -> Option<String> {
    value
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .map(str::to_owned)
}

fn parse_sink_types(value: &Value) -> Vec<SinkType> {
    let Some(items) = value.get("sink_types").and_then(Value::as_array) else {
        return Vec::new();
    };
    items.iter().filter_map(parse_sink_type).collect()
}

fn parse_sink_type(item: &Value) -> Option<SinkType> {
    let id = item.get("id").and_then(Value::as_str)?.trim();
    if id.is_empty() {
        return None;
    }
    let label = non_empty(item.get("label")).unwrap_or_else(|| id.to_owned());
    let description = item
        .get("description")
        .and_then(Value::as_str)
        .map(str::trim)
        .unwrap_or("")
        .to_owned();
    let fields = item
        .get("fields")
        .and_then(Value::as_array)
        .map(|raw| raw.iter().filter_map(parse_field_spec).collect())
        .unwrap_or_default();
    Some(SinkType {
        id: id.to_owned(),
        label,
        description,
        fields,
    })
}

fn parse_field_spec(raw: &Value) -> Option<FieldSpec> {
    let key = raw.get("key").and_then(Value::as_str)?.trim();
    if key.is_empty() {
        return None;
    }
    let label = non_empty(raw.get("label")).unwrap_or_else(|| key.to_owned());
    let required = raw
        .get("required")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let hint = non_empty(raw.get("hint"));
    let raw_default = raw.get("default").cloned().unwrap_or(Value::Null);
    let (kind, default) = match raw.get("type").and_then(Value::as_str).unwrap_or("text") {
        "number" => {
            // Keep the schema's own number: `10` stays 10, `1.5` stays 1.5.
            let default = match &raw_default {
                Value::Number(number) => Value::Number(number.clone()),
                Value::String(text) => text
                    .trim()
                    .parse::<f64>()
                    .ok()
                    .filter(|n| n.is_finite())
                    .map(|n| json!(n))
                    .unwrap_or(json!(0)),
                _ => json!(0),
            };
            (FieldKind::Number, default)
        }
        "bool" => (
            FieldKind::Bool,
            json!(raw_default.as_bool().unwrap_or(false)),
        ),
        "choice" => {
            let options: Vec<FieldOption> = raw
                .get("options")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|option| {
                            let value = match option.get("value") {
                                Some(Value::String(value)) => value.clone(),
                                Some(Value::Null) | None => String::new(),
                                Some(other) => other.to_string(),
                            };
                            let label =
                                non_empty(option.get("label")).unwrap_or_else(|| value.clone());
                            Some(FieldOption { value, label })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let requested = match &raw_default {
                Value::String(value) => value.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            // A default outside the options would be rejected on save; start on the first option.
            let default =
                if options.is_empty() || options.iter().any(|option| option.value == requested) {
                    requested
                } else {
                    options[0].value.clone()
                };
            (FieldKind::Choice(options), json!(default))
        }
        _ => {
            let default = match &raw_default {
                Value::String(value) => value.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            (FieldKind::Text, json!(default))
        }
    };
    Some(FieldSpec {
        key: key.to_owned(),
        label,
        kind,
        default,
        required,
        hint,
    })
}

fn text(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_owned()
}

/// A successful `config.get` / `config.set`: the effective config and its metadata.
#[derive(Clone, Debug)]
pub struct ConfigBundle {
    pub config: Value,
    pub meta: Meta,
}

/// How the tray's global shortcut grab is doing, as reported by the X11 listener.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub enum HotkeyStatus {
    /// Nothing reported yet (before the first grab attempt); the tray looks as usual.
    #[default]
    Unknown,
    /// Grabbed for this accelerator (canonical text, for example `Ctrl+Alt+N`).
    Active(String),
    /// The configured shortcut is empty: nothing is grabbed.
    Disabled,
    /// Couldn't grab: another app owns the combination, there is no X11 display, or the
    /// accelerator couldn't be mapped. The string is a short human-readable reason.
    Unavailable(String),
}

impl HotkeyStatus {
    pub fn is_unavailable(&self) -> bool {
        matches!(self, HotkeyStatus::Unavailable(_))
    }

    pub fn unavailable_reason(&self) -> Option<&str> {
        match self {
            HotkeyStatus::Unavailable(reason) => Some(reason),
            _ => None,
        }
    }
}

/// The toggle accelerator from a config object: `hotkey.toggle`, or the default when the daemon
/// doesn't send the section (an older daemon). An empty string means the shortcut is disabled.
pub fn hotkey_from_config(config: &Value) -> String {
    config
        .get("hotkey")
        .and_then(|hotkey| hotkey.get("toggle"))
        .and_then(Value::as_str)
        .map(|toggle| toggle.trim().to_owned())
        .unwrap_or_else(|| crate::hotkey::DEFAULT_ACCELERATOR.to_owned())
}

/// Tray menu for a status: a disabled status line (plus a queue line when there is one, and the
/// reason when the hotkey couldn't be grabbed), then the actions.
pub fn tray_menu(status: &DaemonStatus, hotkey: &HotkeyStatus) -> Vec<TrayItem> {
    let mut summary = status.summary();
    if hotkey.is_unavailable() {
        summary.push_str(" · hotkey unavailable");
    }
    let mut items = vec![TrayItem::action("status", summary).enabled(false)];
    if let Some(queued) = status.queued_text() {
        items.push(TrayItem::action("queued", queued).enabled(false));
    }
    if let Some(reason) = hotkey.unavailable_reason() {
        items.push(TrayItem::action("hotkey", format!("Hotkey: {reason}")).enabled(false));
    }
    items.push(TrayItem::Separator);
    // A newer release the daemon found: a shortcut straight to Settings → Updates.
    if let Some(label) = update_menu_label(status) {
        items.push(TrayItem::action("update", label));
    }
    items.push(TrayItem::action("settings", "Settings…"));
    items.push(TrayItem::action("retry", "Retry queued notes"));
    items.push(TrayItem::Separator);
    items.push(TrayItem::action("quit", "Quit tray"));
    items
}

/// "Pushnote — Idle", plus the queue and, when the grab failed, "hotkey unavailable".
pub fn tray_tooltip(status: &DaemonStatus, hotkey: &HotkeyStatus) -> String {
    let mut text = status.summary();
    if let Some(queued) = status.queued_text() {
        text.push_str(" · ");
        text.push_str(&queued);
    }
    if hotkey.is_unavailable() {
        text.push_str(" · hotkey unavailable");
    }
    text
}

// ---------------------------------------------------------------- speech models

/// One model from `{"cmd":"stt.models"}`: its id and whether its files are already cached.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SttModel {
    pub id: String,
    pub cached: bool,
}

/// What a model download job is doing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DownloadState {
    Downloading,
    Done,
    Error,
}

/// The latest (or current) model download job. The daemon keeps it at `done` or `error` until
/// the next download starts.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DownloadJob {
    pub model: String,
    pub state: DownloadState,
    pub error: Option<String>,
}

/// The reply to `{"cmd":"stt.models"}`: the suggested models with their cache state, the latest
/// download job, and the folder the daemon caches models in.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct SttModels {
    pub models: Vec<SttModel>,
    pub job: Option<DownloadJob>,
    pub download_dir: String,
}

impl SttModels {
    /// Parse an `stt.models` reply; `Err` carries the daemon's (or a generic) message.
    pub fn from_reply(reply: &Value) -> Result<Self, String> {
        if reply.get("ok").and_then(Value::as_bool) != Some(true) {
            return Err(ipc::reply_error(
                reply,
                "the daemon couldn't list the speech models",
            ));
        }
        let models = reply
            .get("models")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| {
                        let id = item.get("id").and_then(Value::as_str)?.trim();
                        if id.is_empty() {
                            return None;
                        }
                        Some(SttModel {
                            id: id.to_owned(),
                            cached: item.get("cached").and_then(Value::as_bool).unwrap_or(false),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        Ok(Self {
            models,
            job: reply.get("job").and_then(parse_download_job),
            download_dir: reply
                .get("download_dir")
                .and_then(Value::as_str)
                .map(str::trim)
                .unwrap_or("")
                .to_owned(),
        })
    }

    /// Whether `id`'s files are cached, or the latest job finished downloading it.
    pub fn is_cached(&self, id: &str) -> bool {
        self.models
            .iter()
            .any(|model| model.id == id && model.cached)
            || self
                .job
                .as_ref()
                .is_some_and(|job| job.model == id && job.state == DownloadState::Done)
    }
}

fn parse_download_job(value: &Value) -> Option<DownloadJob> {
    let model = value.get("model").and_then(Value::as_str)?.trim();
    if model.is_empty() {
        return None;
    }
    let state = match value.get("state").and_then(Value::as_str)?.trim() {
        "downloading" => DownloadState::Downloading,
        "done" => DownloadState::Done,
        "error" => DownloadState::Error,
        _ => return None,
    };
    let error = value
        .get("error")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|message| !message.is_empty())
        .map(str::to_owned);
    Some(DownloadJob {
        model: model.to_owned(),
        state,
        error,
    })
}

/// Parse an `stt.download` reply: the accepted job, or the daemon's reason (for example a
/// download already running for another model).
pub fn download_from_reply(reply: &Value) -> Result<DownloadJob, String> {
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(ipc::reply_error(
            reply,
            "the daemon couldn't start the download",
        ));
    }
    reply
        .get("job")
        .and_then(parse_download_job)
        .ok_or_else(|| "the daemon sent no download job".to_owned())
}

/// What the STT pane shows for the selected model.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ModelStatus {
    /// The model field is empty.
    Empty,
    /// No `stt.models` reply yet.
    Unknown,
    /// Cached on disk (or the latest job finished downloading it).
    Downloaded,
    /// Not cached; the Download button is available.
    NotDownloaded,
    /// A download of this model is running.
    Downloading,
}

/// The selected model's cache / download status under the model picker.
pub fn selected_model_status(stt: Option<&SttModels>, selected: &str) -> ModelStatus {
    let selected = selected.trim();
    if selected.is_empty() {
        return ModelStatus::Empty;
    }
    let Some(stt) = stt else {
        return ModelStatus::Unknown;
    };
    if stt
        .job
        .as_ref()
        .is_some_and(|job| job.model == selected && job.state == DownloadState::Downloading)
    {
        ModelStatus::Downloading
    } else if stt.is_cached(selected) {
        ModelStatus::Downloaded
    } else {
        ModelStatus::NotDownloaded
    }
}

// ---------------------------------------------------------------- brand icons

/// Freedesktop icon names for the pushnote tray mark. Non-symbolic names: Plasma keeps their
/// amber + charcoal colours instead of recolouring them to the panel text colour. The same
/// artwork rides in the pixmaps below, so hosts that prefer pixmaps (or don't have the theme
/// icons installed) draw the identical mark.
pub const ICON_IDLE: &str = "pushnote-tray";
pub const ICON_RECORDING: &str = "pushnote-tray-recording";

const TRAY_IDLE_22: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/packaging/icons/tray/pushnote-tray-idle-22.png"
));
const TRAY_IDLE_44: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/packaging/icons/tray/pushnote-tray-idle-44.png"
));
const TRAY_RECORDING_22: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/packaging/icons/tray/pushnote-tray-recording-22.png"
));
const TRAY_RECORDING_44: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/packaging/icons/tray/pushnote-tray-recording-44.png"
));

/// The full-colour app icon (256 px PNG), for the app's windows and the desktop entry.
/// Windows uses the executable's icon resource (embedded by build.rs) instead.
#[cfg_attr(windows, allow(dead_code))]
pub const APP_ICON_PNG: &[u8] = include_bytes!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/packaging/icons/hicolor/png/256x256/apps/pushnote.png"
));

/// The tray mark: a charcoal note tile framed in amber with voice bars, or the lit amber tile
/// with one charcoal dot while recording. Both sizes ride in the icon's pixmap list so the
/// panel picks the one that matches its scale.
pub fn tray_icon(recording: bool) -> TrayIcon {
    let (small, large) = if recording {
        (TRAY_RECORDING_22, TRAY_RECORDING_44)
    } else {
        (TRAY_IDLE_22, TRAY_IDLE_44)
    };
    match (TrayIcon::from_png(small), TrayIcon::from_png(large)) {
        (Ok(small), Ok(large)) => large.with_representation(small),
        (Ok(icon), Err(_)) | (Err(_), Ok(icon)) => icon,
        (Err(_), Err(_)) => TrayIcon::rgba(1, 1, vec![0, 0, 0, 0]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn find_type<'a>(meta: &'a Meta, id: &str) -> &'a SinkType {
        meta.sink_types
            .iter()
            .find(|sink_type| sink_type.id == id)
            .expect("type in metadata")
    }

    #[test]
    fn status_texts_cover_every_state_and_an_absent_outbox() {
        let fetch = |reply: Value| {
            let state = reply.get("state").and_then(Value::as_str).unwrap_or("idle");
            let outbox = reply.get("outbox");
            let count = |key: &str| {
                outbox
                    .and_then(|o| o.get(key))
                    .and_then(Value::as_u64)
                    .unwrap_or(0) as u32
            };
            DaemonStatus {
                reachable: true,
                state: state.to_owned(),
                pending: count("pending"),
                failed: count("failed"),
                update: None,
            }
        };
        let idle = fetch(json!({"ok": true, "state": "idle"}));
        assert_eq!(idle.summary(), "Pushnote — Idle");
        assert_eq!(idle.queued_text(), None);
        assert!(!idle.recording());

        let recording =
            fetch(json!({"ok": true, "state": "recording", "outbox": {"pending": 2, "failed": 1}}));
        assert!(recording.recording());
        assert_eq!(recording.summary(), "Pushnote — Recording…");
        assert_eq!(
            recording.queued_text().as_deref(),
            Some("2 notes queued · 1 failed")
        );
        assert_eq!(
            tray_tooltip(&recording, &HotkeyStatus::Unknown),
            "Pushnote — Recording… · 2 notes queued · 1 failed"
        );

        let one = fetch(json!({"ok": true, "state": "transcribing", "outbox": {"pending": 1}}));
        assert_eq!(one.queued_text().as_deref(), Some("1 note queued"));
        let failed_only = fetch(json!({"ok": true, "state": "saving", "outbox": {"failed": 2}}));
        assert_eq!(failed_only.queued_text().as_deref(), Some("2 notes failed"));

        let down = DaemonStatus::default();
        assert_eq!(down.summary(), "Pushnote — Daemon not running");
        assert_eq!(down.queued_text(), None);
        assert!(!down.recording());
        assert_eq!(down.header_text(), "Daemon not running");
    }

    #[test]
    fn tray_menu_shows_status_queue_and_actions() {
        let down = DaemonStatus::default();
        let ids = |menu: &[TrayItem]| {
            menu.iter()
                .filter_map(|item| match item {
                    TrayItem::Action { id, .. } => Some(id.clone()),
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        assert_eq!(
            ids(&tray_menu(&down, &HotkeyStatus::Unknown)),
            ["status", "settings", "retry", "quit"]
        );
        let busy = DaemonStatus {
            reachable: true,
            state: "recording".into(),
            pending: 1,
            failed: 0,
            update: None,
        };
        assert_eq!(
            ids(&tray_menu(&busy, &HotkeyStatus::Unknown)),
            ["status", "queued", "settings", "retry", "quit"]
        );
        // A normal grab (or none configured) leaves the menu and tooltip as they were.
        for quiet in [
            HotkeyStatus::Active("Ctrl+Alt+N".into()),
            HotkeyStatus::Disabled,
        ] {
            assert_eq!(
                ids(&tray_menu(&busy, &quiet)),
                ["status", "queued", "settings", "retry", "quit"]
            );
            assert_eq!(
                tray_tooltip(&busy, &quiet),
                "Pushnote — Recording… · 1 note queued"
            );
        }
        // An unavailable grab is named in the status line, the tooltip, and a menu line with
        // the reason so the conflict is obvious.
        let unavailable =
            HotkeyStatus::Unavailable("Ctrl+Alt+N is already taken by another app".into());
        assert!(unavailable.is_unavailable());
        let menu = tray_menu(&busy, &unavailable);
        assert_eq!(
            ids(&menu),
            ["status", "queued", "hotkey", "settings", "retry", "quit"]
        );
        let text = |item: &TrayItem| match item {
            TrayItem::Action { label, .. } => Some(label.clone()),
            _ => None,
        };
        assert_eq!(
            text(&menu[0]).as_deref(),
            Some("Pushnote — Recording… · hotkey unavailable")
        );
        assert_eq!(
            text(&menu[2]).as_deref(),
            Some("Hotkey: Ctrl+Alt+N is already taken by another app")
        );
        assert_eq!(
            tray_tooltip(&busy, &unavailable),
            "Pushnote — Recording… · 1 note queued · hotkey unavailable"
        );
        assert_eq!(
            unavailable.unavailable_reason(),
            Some("Ctrl+Alt+N is already taken by another app")
        );
        assert_eq!(HotkeyStatus::Disabled.unavailable_reason(), None);
    }

    #[test]
    fn hotkey_from_config_reads_toggle_or_defaults() {
        assert_eq!(
            hotkey_from_config(&json!({"hotkey": {"toggle": "Ctrl+Alt+N"}})),
            "Ctrl+Alt+N"
        );
        assert_eq!(
            hotkey_from_config(&json!({"hotkey": {"toggle": "  Shift+F9  "}})),
            "Shift+F9"
        );
        assert_eq!(
            hotkey_from_config(&json!({"hotkey": {"toggle": ""}})),
            "",
            "empty disables the shortcut"
        );
        assert_eq!(
            hotkey_from_config(&json!({})),
            "Meta+Alt+N",
            "an older daemon without the section gets the default"
        );
        assert_eq!(
            hotkey_from_config(&json!({"hotkey": {"toggle": 5}})),
            "Meta+Alt+N"
        );
        assert_eq!(hotkey_from_config(&json!({"hotkey": null})), "Meta+Alt+N");
    }

    #[test]
    fn meta_parses_sink_types_with_every_field_kind() {
        let meta = Meta::from_value(&json!({
            "version": "0.1.0",
            "config_path": "/home/me/.config/pushnote/config.toml",
            "audio_sources": [{"id": "alsa_input.usb-x", "label": "USB Mic Mono"}],
            "stt_models": ["large-v3-turbo", "small"],
            "stt_devices": ["cuda", "cpu"],
            "stt_compute_types": ["float16", "int8"],
            "preview_modes": ["overlay", "auto", "kdialog", "none"],
            "sink_types": [
                {"id": "notecraft", "label": "Notecraft", "description": "A notebook.", "fields": [
                    {"key": "notebook", "label": "Notebook", "type": "text", "default": "Pushnote", "required": true},
                    {"key": "page_format", "label": "Page format", "type": "choice", "default": "cmgfm", "required": false,
                     "options": [{"value": "cmgfm", "label": "Markdown (cmgfm)"}, {"value": "", "label": "Notebook default"}]}
                ]},
                {"id": "myapp", "description": "Plugin type.", "fields": [
                    {"key": "title", "type": "text", "default": "hello", "required": true, "hint": "Shown as the title."},
                    {"key": "count", "type": "number", "default": 3},
                    {"key": "loud", "type": "bool", "default": true},
                    {"key": "weird", "type": "mystery", "default": 7},
                    {"key": "", "type": "text"}
                ]},
                {"id": "", "label": "skip me"}
            ]
        }));
        assert_eq!(
            meta.sink_types.len(),
            2,
            "entries without an id are skipped"
        );
        let notecraft = find_type(&meta, "notecraft");
        assert_eq!(notecraft.label, "Notecraft");
        assert_eq!(notecraft.description, "A notebook.");
        assert_eq!(notecraft.fields[0].kind, FieldKind::Text);
        assert_eq!(notecraft.fields[0].default, json!("Pushnote"));
        assert!(notecraft.fields[0].required);
        assert_eq!(notecraft.fields[0].hint, None);
        assert_eq!(
            notecraft.fields[1].kind,
            FieldKind::Choice(vec![
                FieldOption {
                    value: "cmgfm".into(),
                    label: "Markdown (cmgfm)".into()
                },
                FieldOption {
                    value: "".into(),
                    label: "Notebook default".into()
                },
            ])
        );
        let myapp = find_type(&meta, "myapp");
        assert_eq!(myapp.label, "myapp", "a missing label falls back to the id");
        assert_eq!(myapp.fields.len(), 4, "the keyless field is skipped");
        assert_eq!(myapp.fields[0].label, "title");
        assert_eq!(myapp.fields[0].hint.as_deref(), Some("Shown as the title."));
        assert_eq!(myapp.fields[1].kind, FieldKind::Number);
        assert_eq!(myapp.fields[1].default, json!(3));
        assert_eq!(myapp.fields[2].kind, FieldKind::Bool);
        assert_eq!(myapp.fields[2].default, json!(true));
        assert_eq!(
            myapp.fields[3].kind,
            FieldKind::Text,
            "an unknown type is edited as text"
        );
        assert_eq!(myapp.fields[3].default, json!("7"));
        assert_eq!(meta.audio_sources[0].label, "USB Mic Mono");
        assert_eq!(meta.stt_devices, ["cuda", "cpu"]);
    }

    #[test]
    fn meta_without_sink_types_falls_back_to_the_five_builtins() {
        let meta = Meta::from_value(&json!({}));
        let ids: Vec<&str> = meta.sink_types.iter().map(|t| t.id.as_str()).collect();
        assert_eq!(
            ids,
            ["markdown", "notecraft", "anchor", "command", "webhook"]
        );
        let webhook = find_type(&meta, "webhook");
        assert_eq!(webhook.fields[0].key, "url");
        assert!(webhook.fields[0].required);
        assert_eq!(webhook.fields[2].kind, FieldKind::Number);
    }

    #[test]
    fn stt_models_reply_parses_cache_job_and_dir() {
        let reply = json!({
            "ok": true,
            "models": [
                {"id": "large-v3-turbo", "cached": true},
                {"id": "medium", "cached": false},
                {"id": "", "cached": true},
                {"cached": true},
                {"id": "small"}
            ],
            "job": {"model": "medium", "state": "downloading", "error": null},
            "download_dir": "/home/me/.cache/huggingface/hub",
        });
        let stt = SttModels::from_reply(&reply).expect("parsed");
        let ids: Vec<&str> = stt.models.iter().map(|m| m.id.as_str()).collect();
        assert_eq!(ids, ["large-v3-turbo", "medium", "small"]);
        assert!(stt.is_cached("large-v3-turbo"));
        assert!(!stt.is_cached("medium"));
        assert!(
            !stt.is_cached("small"),
            "a missing cached flag means not cached"
        );
        assert!(!stt.is_cached("nope"));
        let job = stt.job.as_ref().expect("job");
        assert_eq!(job.model, "medium");
        assert_eq!(job.state, DownloadState::Downloading);
        assert_eq!(job.error, None);
        assert_eq!(stt.download_dir, "/home/me/.cache/huggingface/hub");

        // No job, no directory: still a valid reply.
        let empty = SttModels::from_reply(&json!({"ok": true, "models": []})).expect("parsed");
        assert!(empty.models.is_empty() && empty.job.is_none() && empty.download_dir.is_empty());

        // Error states carry their message; an unknown state or a job without a model is ignored.
        let failed = SttModels::from_reply(&json!({
            "ok": true,
            "models": [],
            "job": {"model": "medium", "state": "error", "error": " read timed out "},
        }))
        .expect("parsed");
        let job = failed.job.expect("job");
        assert_eq!(job.state, DownloadState::Error);
        assert_eq!(job.error.as_deref(), Some("read timed out"));
        let done = SttModels::from_reply(&json!({
            "ok": true, "models": [{"id": "medium", "cached": false}],
            "job": {"model": "medium", "state": "done"},
        }))
        .expect("parsed");
        assert!(
            done.is_cached("medium"),
            "a done job means the model is cached even before the list catches up"
        );
        for bad in [
            json!({"ok": true, "job": {"model": "medium", "state": "weird"}}),
            json!({"ok": true, "job": {"model": " ", "state": "done"}}),
            json!({"ok": true, "job": "downloading"}),
        ] {
            let parsed = SttModels::from_reply(&bad).expect("parsed");
            assert!(parsed.job.is_none(), "{bad}");
        }

        let refused = SttModels::from_reply(&json!({"ok": false, "error": "models unavailable"}))
            .expect_err("not ok");
        assert_eq!(refused, "models unavailable");
    }

    #[test]
    fn download_reply_parses_accepted_job_and_refusal() {
        let job = download_from_reply(&json!({
            "ok": true,
            "job": {"model": "medium", "state": "downloading", "error": null},
        }))
        .expect("accepted");
        assert_eq!(job.model, "medium");
        assert_eq!(job.state, DownloadState::Downloading);

        // Already cached: the daemon answers done without downloading.
        let cached = download_from_reply(&json!({
            "ok": true,
            "job": {"model": "large-v3-turbo", "state": "done", "error": null},
        }))
        .expect("accepted");
        assert_eq!(cached.state, DownloadState::Done);

        let busy = download_from_reply(&json!({
            "ok": false,
            "error": "a download is already running (medium)",
        }))
        .expect_err("refused");
        assert_eq!(busy, "a download is already running (medium)");
        assert_eq!(
            download_from_reply(&json!({"ok": true})).expect_err("no job"),
            "the daemon sent no download job"
        );
        assert_eq!(
            download_from_reply(&json!({"ok": false})).expect_err("no message"),
            "the daemon couldn't start the download"
        );
    }

    #[test]
    fn selected_model_status_tracks_cache_jobs_and_custom_ids() {
        assert_eq!(selected_model_status(None, "medium"), ModelStatus::Unknown);
        assert_eq!(
            selected_model_status(None, "  "),
            ModelStatus::Empty,
            "an empty model field has no status"
        );
        let mut stt = SttModels::from_reply(&json!({
            "ok": true,
            "models": [
                {"id": "large-v3-turbo", "cached": true},
                {"id": "medium", "cached": false}
            ],
            "job": null,
        }))
        .expect("parsed");
        assert_eq!(
            selected_model_status(Some(&stt), " large-v3-turbo "),
            ModelStatus::Downloaded
        );
        assert_eq!(
            selected_model_status(Some(&stt), "medium"),
            ModelStatus::NotDownloaded
        );
        assert_eq!(
            selected_model_status(Some(&stt), "tiny-custom"),
            ModelStatus::NotDownloaded,
            "a custom id works the same way"
        );

        stt.job = Some(DownloadJob {
            model: "medium".into(),
            state: DownloadState::Downloading,
            error: None,
        });
        assert_eq!(
            selected_model_status(Some(&stt), "medium"),
            ModelStatus::Downloading
        );
        assert_eq!(
            selected_model_status(Some(&stt), "large-v3-turbo"),
            ModelStatus::Downloaded,
            "selecting another model while one downloads keeps its own status"
        );
        assert_eq!(
            selected_model_status(Some(&stt), "tiny-custom"),
            ModelStatus::NotDownloaded
        );

        stt.job = Some(DownloadJob {
            model: "medium".into(),
            state: DownloadState::Error,
            error: Some("boom".into()),
        });
        assert_eq!(
            selected_model_status(Some(&stt), "medium"),
            ModelStatus::NotDownloaded,
            "a failed download leaves the model available to retry"
        );

        stt.job = Some(DownloadJob {
            model: "tiny-custom".into(),
            state: DownloadState::Done,
            error: None,
        });
        assert_eq!(
            selected_model_status(Some(&stt), "tiny-custom"),
            ModelStatus::Downloaded
        );
    }

    #[test]
    fn embedded_tray_and_app_icons_decode() {
        for recording in [false, true] {
            let icon = tray_icon(recording);
            assert!(
                icon.bitmap_count() >= 2,
                "22 and 44 px bitmaps ride in the icon"
            );
        }
        // Non-symbolic names: Plasma keeps the tray mark coloured instead of recolouring it.
        assert_eq!(ICON_IDLE, "pushnote-tray");
        assert_eq!(ICON_RECORDING, "pushnote-tray-recording");
        assert!(!ICON_IDLE.ends_with("-symbolic") && !ICON_RECORDING.ends_with("-symbolic"));
        // PNG header: 8-byte signature, then the IHDR chunk with width and height (big endian).
        assert_eq!(&APP_ICON_PNG[..8], b"\x89PNG\r\n\x1a\n");
        let width = u32::from_be_bytes([
            APP_ICON_PNG[16],
            APP_ICON_PNG[17],
            APP_ICON_PNG[18],
            APP_ICON_PNG[19],
        ]);
        let height = u32::from_be_bytes([
            APP_ICON_PNG[20],
            APP_ICON_PNG[21],
            APP_ICON_PNG[22],
            APP_ICON_PNG[23],
        ]);
        assert_eq!((width, height), (256, 256));
    }

    #[test]
    fn status_reply_parses_the_optional_update_object() {
        // Newer daemon: an update object rides inside the status reply.
        let check = json!({
            "ok": true,
            "current": "0.2.2",
            "latest": "v0.2.3",
            "has_update": true,
            "release_url": "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3",
            "checked_at": "2026-12-23T14:05:07-06:00",
            "assets": [{"name": "pushnote_0.2.3_amd64.deb"}],
        });
        let status = DaemonStatus::from_reply(&json!({
            "ok": true, "state": "idle", "outbox": {"pending": 0}, "update": check,
        }))
        .expect("parsed");
        assert!(status.reachable);
        let info = status
            .update
            .as_ref()
            .expect("update")
            .as_ref()
            .expect("ok");
        assert_eq!(info.current, "0.2.2");
        assert_eq!(info.latest, "v0.2.3");
        assert!(info.has_update);
        assert_eq!(
            info.release_url,
            "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3"
        );
        assert_eq!(info.checked_at, "2026-12-23T14:05:07-06:00");

        // A failed check keeps its error message.
        let failed = DaemonStatus::from_reply(&json!({
            "ok": true, "state": "idle",
            "update": {"ok": false, "error": "network error: timed out", "checked_at": "..."},
        }))
        .expect("parsed");
        assert_eq!(failed.update, Some(Err("network error: timed out".into())));
        let unnamed = DaemonStatus::from_reply(&json!({
            "ok": true, "update": {"ok": false},
        }))
        .expect("parsed");
        assert_eq!(
            unnamed.update,
            Some(Err("the daemon's last update check failed".into()))
        );

        // Older daemons omit `update`, or send null: no update state, not an error.
        for reply in [
            json!({"ok": true, "state": "idle"}),
            json!({"ok": true, "state": "idle", "update": null}),
            json!({"ok": true, "state": "idle", "update": "soon"}),
            json!({"ok": true, "state": "idle", "update": {"latest": "v9.9.9"}}),
        ] {
            let parsed = DaemonStatus::from_reply(&reply).expect("parsed");
            assert_eq!(parsed.update, None, "{reply}");
        }
        // Lenient fields: missing values stay empty, has_update defaults off.
        let sparse = DaemonStatus::from_reply(&json!({
            "ok": true, "update": {"ok": true, "latest": " v0.2.4 "},
        }))
        .expect("parsed");
        let info = sparse.update.expect("update").expect("ok");
        assert_eq!(info.latest, "v0.2.4");
        assert!(!info.has_update);
        assert!(!info.pending, "a missing pending field defaults to false");
        assert!(info.current.is_empty() && info.release_url.is_empty());
        // Not an ok reply at all is not a reachable daemon.
        assert!(DaemonStatus::from_reply(&json!({"ok": false, "error": "nope"})).is_none());
    }

    #[test]
    fn check_reply_parses_top_level_fields_and_refusals() {
        let info = check_from_reply(&json!({
            "ok": true,
            "current": "0.2.2",
            "latest": "v0.2.3",
            "has_update": true,
            "release_url": "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3",
            "checked_at": "2026-12-23T14:05:07-06:00",
            "assets": [{"name": "Pushnote-Setup-0.2.3.exe", "url": "https://example.test/x", "size": 42}]
        }))
        .expect("checked");
        assert_eq!(info.current, "0.2.2");
        assert_eq!(info.latest, "v0.2.3");
        assert!(info.has_update);
        assert_eq!(
            info.release_url,
            "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3"
        );
        let up_to_date = check_from_reply(&json!({
            "ok": true, "current": "0.2.3", "latest": "v0.2.3", "has_update": false,
        }))
        .expect("checked");
        assert!(!up_to_date.has_update);
        assert!(!up_to_date.pending);
        // The release exists but this platform's assets are still uploading.
        let pending = check_from_reply(&json!({
            "ok": true,
            "current": "0.2.2",
            "latest": "v0.2.5",
            "has_update": false,
            "pending": true,
            "release_url": "https://github.com/MikeCase/pushnote/releases/tag/v0.2.5",
            "checked_at": "2026-12-23T14:05:07-06:00",
            "assets": [{"name": "pushnote-linux-x86_64.tar.gz"}],
        }))
        .expect("checked");
        assert!(!pending.has_update);
        assert!(pending.pending);
        assert_eq!(pending.latest, "v0.2.5");
        // Lenient: a non-bool pending reads as false.
        let odd = check_from_reply(&json!({"ok": true, "pending": "yes"})).expect("ok");
        assert!(!odd.pending);
        assert_eq!(
            check_from_reply(&json!({
                "ok": false,
                "error": "GitHub API rate limit or access denied (HTTP 403)",
            }))
            .expect_err("failed"),
            "GitHub API rate limit or access denied (HTTP 403)"
        );
        assert_eq!(
            check_from_reply(&json!({"ok": false})).expect_err("failed"),
            "the daemon couldn't check for updates"
        );
        // A daemon that doesn't know the command.
        assert_eq!(
            check_from_reply(&json!({"ok": false, "error": "unknown command: update.check"}))
                .expect_err("failed"),
            "unknown command: update.check"
        );
        // Lenient when fields are missing.
        let bare = check_from_reply(&json!({"ok": true})).expect("ok");
        assert!(!bare.has_update && bare.latest.is_empty());
    }

    #[test]
    fn install_reply_parses_windows_linux_and_refusals() {
        let win = install_from_reply(&json!({
            "ok": true, "installing": true, "version": "v0.2.3",
        }))
        .expect("installing");
        assert!(win.installing);
        assert!(!win.downloaded);
        assert_eq!(win.version, "v0.2.3");
        assert!(win.path.is_empty() && win.command.is_empty());

        let linux = install_from_reply(&json!({
            "ok": true,
            "downloaded": true,
            "path": "/home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb",
            "command": "sudo apt install /home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb",
            "version": "v0.2.3",
        }))
        .expect("downloaded");
        assert!(linux.downloaded);
        assert!(!linux.installing);
        assert_eq!(
            linux.path,
            "/home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb"
        );
        assert_eq!(
            linux.command,
            "sudo apt install /home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb"
        );
        assert_eq!(linux.version, "v0.2.3");

        assert_eq!(
            install_from_reply(&json!({"ok": false, "error": "up to date"})).expect_err("refused"),
            "up to date"
        );
        assert_eq!(
            install_from_reply(&json!({"ok": false})).expect_err("refused"),
            "the daemon couldn't install the update"
        );
        let bare = install_from_reply(&json!({"ok": true})).expect("ok");
        assert_eq!(bare, InstallResult::default());
    }

    #[test]
    fn tray_menu_shows_an_update_item_only_when_one_is_available() {
        let ids = |menu: &[TrayItem]| {
            menu.iter()
                .filter_map(|item| match item {
                    TrayItem::Action { id, .. } => Some(id.clone()),
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        let label = |menu: &[TrayItem], id: &str| {
            menu.iter().find_map(|item| match item {
                TrayItem::Action {
                    id: item_id, label, ..
                } if item_id == id => Some(label.clone()),
                _ => None,
            })
        };
        let info = |has_update: bool, latest: &str| UpdateInfo {
            current: "0.2.2".into(),
            latest: latest.into(),
            has_update,
            pending: false,
            release_url: "https://github.com/MikeCase/pushnote/releases/tag/v0.2.3".into(),
            checked_at: "2026-12-23T14:05:07-06:00".into(),
        };
        let status_with = |update| DaemonStatus {
            reachable: true,
            state: "idle".into(),
            pending: 0,
            failed: 0,
            update,
        };

        let available = status_with(Some(Ok(info(true, "v0.2.3"))));
        let menu = tray_menu(&available, &HotkeyStatus::Unknown);
        assert_eq!(
            ids(&menu),
            ["status", "update", "settings", "retry", "quit"]
        );
        assert_eq!(
            label(&menu, "update").as_deref(),
            Some("Update available: v0.2.3…")
        );
        assert_eq!(
            update_menu_label(&available).as_deref(),
            Some("Update available: v0.2.3…")
        );

        // Up to date, still publishing, a failed check, or no report at all leaves the menu
        // as it was.
        let mut publishing = info(false, "v0.2.3");
        publishing.pending = true;
        for quiet in [
            status_with(Some(Ok(info(false, "v0.2.2")))),
            status_with(Some(Ok(publishing))),
            status_with(Some(Err("network error".into()))),
            status_with(None),
            DaemonStatus::default(),
        ] {
            assert_eq!(
                ids(&tray_menu(&quiet, &HotkeyStatus::Unknown)),
                ["status", "settings", "retry", "quit"],
                "{quiet:?}"
            );
            assert_eq!(update_menu_label(&quiet), None);
        }
        // A missing tag still gets a sensible label.
        let bare = status_with(Some(Ok(info(true, ""))));
        assert_eq!(
            update_menu_label(&bare).as_deref(),
            Some("Update available…")
        );
    }

    #[test]
    fn version_and_checked_at_display_helpers() {
        assert_eq!(version_label("0.2.2"), "v0.2.2");
        assert_eq!(version_label(" v0.2.3 "), "v0.2.3");
        assert_eq!(version_label("V0.2.3"), "V0.2.3");
        assert_eq!(version_label(""), "unknown");
        assert_eq!(version_label("  "), "unknown");

        assert_eq!(
            checked_at_text("2026-12-23T14:05:07-06:00").as_deref(),
            Some("2026-12-23 14:05")
        );
        assert_eq!(
            checked_at_text("2026-12-23 14:05:07").as_deref(),
            Some("2026-12-23 14:05")
        );
        assert_eq!(checked_at_text("2026-12-23").as_deref(), Some("2026-12-23"));
        assert_eq!(checked_at_text("just now").as_deref(), Some("just now"));
        assert_eq!(checked_at_text("   "), None);
    }
}
