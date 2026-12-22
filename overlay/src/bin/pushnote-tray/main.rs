//! pushnote-tray — the tray app for pushnote: a StatusNotifierItem with the daemon's status and
//! actions, the Settings window and the recording pill, all talking to the pushnote daemon over
//! its unix socket. The daemon does the recording and STT; this process only watches and edits.
//!
//! Architecture: one background worker owns every socket request (a status poll every 400 ms,
//! plus `config.get`, `config.set` and `retry` jobs sent from the tray and the window) and pushes
//! results into the app state, the tray menu and the recording overlay. The UI thread never
//! blocks on the daemon.

#[path = "../../theme.rs"]
mod theme;

mod config_model;
mod control;
mod ipc;
mod model;
mod panes;
mod pill;
mod state;
mod ui;
mod widgets;

use std::path::Path;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use rune::{
    App, AppHandle, AppSpec, DisplayTarget, KeyPolicy, OverlayHandle, OverlayInput, OverlayLevel,
    OverlayOptions, OverlaySpec, RunOptions, ScreenEdge, Tray, TrayEvent, TraySpec, Tx, WindowSpec,
};
use serde_json::Value;

use model::{ConfigBundle, DaemonStatus, Meta};
use state::{Job, Pane, SaveState, State};

const WINDOW_TITLE: &str = "Pushnote Settings";
const WINDOW_SIZE: (f32, f32) = (820.0, 720.0);
const WINDOW_MIN: (f32, f32) = (720.0, 560.0);
/// How often the worker asks the daemon for its status.
const POLL_EVERY: Duration = Duration::from_millis(400);

/// Review states for `--scene NAME` (headless snapshots and the tooling CLI).
const SCENES: &[(&str, fn(&mut State))] = &[
    ("apps", |s| s.pane = Pane::Apps),
    ("audio", |s| s.pane = Pane::Audio),
    ("stt", |s| s.pane = Pane::Stt),
    ("preview", |s| s.pane = Pane::Preview),
    // Notes apps: a longer list with Command and Webhook filled in. New apps are appended to the
    // list; the scene moves them to the top so a single snapshot shows them.
    ("five", |s| {
        s.pane = Pane::Apps;
        s.add_sink("command");
        s.add_sink("webhook");
        s.draft.set_field_text("command", "command", "~/bin/add-to-my-notes");
        s.draft.set_field_text("webhook", "url", "https://hooks.example.test/pushnote");
        s.draft.set_field_text("webhook", "headers", "{\"Authorization\":\"Bearer 9f2c…\"}");
        s.draft.sinks.rotate_right(2);
    }),
    // A plugin type with its own fields, brought to the top for the snapshot.
    ("plugin", |s| {
        s.pane = Pane::Apps;
        s.add_sink("myapp");
        s.draft.sinks.rotate_right(1);
    }),
    // The Add notes app chooser over the pane.
    ("add", |s| {
        s.pane = Pane::Apps;
        s.open_add();
    }),
    // A freshly added Webhook app: URL is required and still empty, so Save reports it.
    ("missing", |s| {
        s.pane = Pane::Apps;
        s.add_sink("webhook");
        s.draft.sinks.rotate_right(1);
        s.request_save();
    }),
    // Default moved to Anchor: its switch is locked on, Notecraft offers "Make default".
    ("default-anchor", |s| {
        s.pane = Pane::Apps;
        s.choose_default("anchor");
    }),
    // Default removed: the next enabled app takes over.
    ("removed", |s| {
        s.pane = Pane::Apps;
        s.remove_sink("notecraft");
    }),
    // Every notes app removed: the empty state plus the list-level error from a save attempt.
    ("empty", |s| {
        s.pane = Pane::Apps;
        let ids: Vec<String> = s.draft.sinks.iter().map(|instance| instance.id.clone()).collect();
        for id in ids {
            s.remove_sink(&id);
        }
        s.request_save();
    }),
    ("dirty", |s| {
        s.pane = Pane::Audio;
        s.draft.silence_hold_ms.replace_text("900");
    }),
    ("saved", |s| s.save = SaveState::Saved),
    ("invalid", |s| {
        s.pane = Pane::Audio;
        s.draft.silence_hold_ms.replace_text("soon");
        s.draft.max_seconds.replace_text("0");
        s.request_save();
    }),
    ("offline", |s| s.on_status(DaemonStatus::default())),
    ("error", |s| {
        s.loaded = None;
        s.loading = false;
        s.load_error = Some("daemon not running (no socket at /run/user/1000/pushnote.sock)".into());
        s.on_status(DaemonStatus::default());
    }),
    ("loading", |s| {
        s.loaded = None;
        s.loading = true;
        s.load_error = None;
    }),
];

fn placeholder_state() -> State {
    unreachable!("pushnote-tray supplies its state with App::init")
}

fn main() {
    let fixture = match fixture_from_env() {
        Ok(fixture) => fixture,
        Err(err) => {
            eprintln!("pushnote-tray: {err}");
            std::process::exit(2);
        }
    };
    // One tray per session: a second launch (desktop entry, `--settings`) asks the running tray
    // to open its Settings window and exits. Fixture runs never touch the session socket.
    let (owner, listener) = if fixture.is_some() {
        (false, None)
    } else {
        match control::claim() {
            control::Claim::Owner(listener) => (true, Some(listener)),
            control::Claim::HandedOver => return,
            control::Claim::Unavailable => (false, None),
        }
    };
    let want_settings = std::env::var_os("PUSHNOTE_TRAY_OPEN").is_some()
        || std::env::args().any(|arg| arg == "--settings");
    // The pushnote mark in the window's title bar and window switcher.
    if let Err(err) = rune::set_app_icon(model::APP_ICON_PNG.to_vec()) {
        eprintln!("pushnote-tray: couldn't set the window icon: {err}");
    }
    rune::run_windows_with(RunOptions { accessory: true }, move |_displays| {
        let (jobs_tx, jobs_rx) = mpsc::channel::<Job>();
        let mut state = State::new(jobs_tx.clone());
        if let Some(fixture) = &fixture {
            if let Some(status) = &fixture.status {
                state.on_status(status.clone());
            }
            if let Some(result) = &fixture.config_get {
                state.on_loaded(result.clone());
            }
            if let Some(pane) = fixture.pane {
                state.pane = pane;
            }
        }
        let spec = AppSpec {
            scenes: SCENES,
            min_size: Some(WINDOW_MIN),
            ..AppSpec::new(WINDOW_TITLE, WINDOW_SIZE, placeholder_state, ui::view)
        };
        let mut app = App::new(spec)
            .init(move || state)
            .keep_running()
            .on_close(settings_closed);
        if fixture.is_none() {
            // No window at launch; the tray opens it. Closing it keeps the tray running.
            app = app.windowless();
        }
        let app_handle = app.handle();
        // The recording pill: top-center, click-through, never takes keyboard focus.
        let pill = app.overlay(
            OverlaySpec::new("pushnote-recording", pill::window_size(), pill::view)
                .edge(ScreenEdge::Top)
                .margin(pill::TOP_MARGIN)
                .animate_reveal()
                .on_availability(pill::on_availability)
                .options(OverlayOptions {
                    display: DisplayTarget::Primary,
                    level: OverlayLevel::AboveOverlays,
                    input: OverlayInput::None,
                    keys: KeyPolicy::None,
                    prewarm: true,
                    ..Default::default()
                }),
            pill::Pill::default(),
        );
        let pill_for_cb = pill.clone();
        pill.update(move |p, _| p.handle = Some(pill_for_cb));

        let Some(fixture) = fixture else {
            let tray_slot: Arc<Mutex<Option<Tray>>> = Arc::new(Mutex::new(None));
            let shared: Arc<Mutex<DaemonStatus>> = Arc::new(Mutex::new(DaemonStatus::default()));
            start_tray(app_handle.clone(), jobs_tx.clone(), tray_slot.clone(), shared.clone());
            if let Some(listener) = listener {
                control::serve(listener, jobs_tx.clone(), app_handle.clone());
            }
            spawn_worker(app_handle, jobs_rx, tray_slot, shared, pill);
            if want_settings {
                let _ = jobs_tx.send(Job::OpenSettings);
            }
            return vec![WindowSpec::from_app("settings", app)];
        };

        // Fixture mode: a static, deterministic window for headless snapshots and review.
        // No tray, no worker; whatever the fixture's status says is what the pill shows.
        if fixture.status.as_ref().is_some_and(DaemonStatus::recording) {
            pill.show();
        }
        drop(jobs_rx);
        vec![WindowSpec::from_app("settings", app)]
    });
    if owner {
        let _ = std::fs::remove_file(control::socket_path());
    }
}

/// Closing the settings window hides it; the tray keeps running and the next open reloads.
fn settings_closed(s: &mut State, _tx: &mut Tx) {
    s.field_errors.clear();
    if matches!(s.save, SaveState::Saved | SaveState::Failed(_)) {
        s.save = SaveState::Idle;
    }
}

// ---------------------------------------------------------------- tray

fn start_tray(
    app: AppHandle<State>,
    jobs: Sender<Job>,
    tray_slot: Arc<Mutex<Option<Tray>>>,
    shared: Arc<Mutex<DaemonStatus>>,
) {
    let spec = TraySpec::new("pushnote-tray", "Pushnote", model::tray_icon(false))
        .icon_name(model::ICON_IDLE)
        .tooltip("Pushnote")
        .menu(model::tray_menu(&DaemonStatus::default()));
    let jobs_for_cb = jobs.clone();
    let slot_for_cb = tray_slot.clone();
    let shared_for_cb = shared.clone();
    let result = Tray::new(spec, move |event| match event {
        TrayEvent::Activate { .. } => {
            let _ = jobs_for_cb.send(Job::OpenSettings);
        }
        TrayEvent::MenuOpened => {
            // Rebuild from the latest status so the menu is never a poll tick stale.
            let status = shared_for_cb
                .lock()
                .map(|guard| guard.clone())
                .unwrap_or_default();
            if let Ok(guard) = slot_for_cb.lock()
                && let Some(tray) = guard.as_ref()
            {
                tray.set_menu(model::tray_menu(&status));
            }
        }
        TrayEvent::Menu(id) => match id.as_str() {
            "settings" => {
                let _ = jobs_for_cb.send(Job::OpenSettings);
            }
            "retry" => {
                let _ = jobs_for_cb.send(Job::Retry);
            }
            "quit" => app.quit(),
            _ => {}
        },
        _ => {}
    });
    match result {
        Ok(tray) => {
            *tray_slot.lock().unwrap_or_else(|e| e.into_inner()) = Some(tray);
        }
        Err(err) => eprintln!(
            "pushnote-tray: tray unavailable ({err}); settings and the recording pill still work"
        ),
    }
}

// ---------------------------------------------------------------- worker

fn spawn_worker(
    app: AppHandle<State>,
    rx: Receiver<Job>,
    tray: Arc<Mutex<Option<Tray>>>,
    shared: Arc<Mutex<DaemonStatus>>,
    pill: OverlayHandle<pill::Pill>,
) {
    let worker = Worker {
        app,
        tray,
        shared,
        pill,
        last: DaemonStatus::default(),
        recording_since: None,
        shown_seconds: None,
    };
    let spawned = std::thread::Builder::new()
        .name("pushnote-tray".into())
        .spawn(move || worker.run(rx));
    if let Err(err) = spawned {
        eprintln!("pushnote-tray: couldn't start the daemon watcher: {err}");
    }
}

struct Worker {
    app: AppHandle<State>,
    tray: Arc<Mutex<Option<Tray>>>,
    shared: Arc<Mutex<DaemonStatus>>,
    pill: OverlayHandle<pill::Pill>,
    last: DaemonStatus,
    recording_since: Option<Instant>,
    shown_seconds: Option<u64>,
}

impl Worker {
    fn run(mut self, rx: Receiver<Job>) {
        let mut next_poll = Instant::now();
        loop {
            let wait = next_poll.saturating_duration_since(Instant::now());
            match rx.recv_timeout(wait) {
                Ok(job) => {
                    self.handle_job(job);
                    // After any job, refresh the status right away.
                    next_poll = Instant::now();
                }
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => break,
            }
            if Instant::now() >= next_poll {
                let status = DaemonStatus::fetch();
                self.tick(&status);
                next_poll = Instant::now() + POLL_EVERY;
            }
        }
    }

    fn handle_job(&mut self, job: Job) {
        match job {
            Job::OpenSettings => {
                if self.app.is_visible() {
                    // Already open: bring it forward and keep whatever is being edited.
                    self.app.open();
                    return;
                }
                let result = load_bundle();
                self.app.update(move |s, _| s.on_loaded(result));
                self.app.open();
            }
            Job::Reload => {
                let result = load_bundle();
                self.app.update(move |s, _| s.on_loaded(result));
            }
            Job::Save(config) => {
                let result = save_config(&config);
                self.app.update(move |s, _| s.on_saved(result));
            }
            Job::Retry => {
                if let Err(err) = ipc::retry() {
                    eprintln!("pushnote-tray: retry failed: {err}");
                }
            }
        }
    }

    fn tick(&mut self, status: &DaemonStatus) {
        if status != &self.last {
            self.last = status.clone();
            if let Ok(mut guard) = self.shared.lock() {
                *guard = status.clone();
            }
            let icon_name = if status.recording() {
                model::ICON_RECORDING
            } else {
                model::ICON_IDLE
            };
            if let Ok(guard) = self.tray.lock()
                && let Some(tray) = guard.as_ref()
            {
                tray.set_menu(model::tray_menu(status));
                tray.set_tooltip(model::tray_tooltip(status));
                // The tray mark: the themed full-colour icon (`pushnote-tray` /
                // `pushnote-tray-recording`) and the embedded coloured pixmaps, so hosts that
                // prefer either path show the same amber + charcoal tile.
                tray.set_icon_name(icon_name.to_owned());
                if let Err(err) = tray.set_icon(model::tray_icon(status.recording())) {
                    eprintln!("pushnote-tray: couldn't update the tray icon: {err}");
                }
            }
            let status_for_ui = status.clone();
            self.app.update(move |s, _| s.on_status(status_for_ui.clone()));
        }

        // Recording pill: shown while the daemon records, its clock ticking once a second.
        if status.recording() {
            match self.recording_since {
                Some(since) => {
                    let seconds = since.elapsed().as_secs();
                    if self.shown_seconds != Some(seconds) {
                        self.shown_seconds = Some(seconds);
                        self.pill.update(move |p, _| p.seconds = seconds);
                    }
                }
                None => {
                    self.recording_since = Some(Instant::now());
                    self.shown_seconds = Some(0);
                    self.pill.update(|p, _| p.seconds = 0);
                    self.pill.show();
                }
            }
        } else if self.recording_since.take().is_some() {
            self.shown_seconds = None;
            self.pill.hide();
        }
    }
}

fn load_bundle() -> Result<ConfigBundle, String> {
    let reply = ipc::config_get()?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(ipc::reply_error(&reply, "the daemon couldn't load the config"));
    }
    let config = reply
        .get("config")
        .filter(|config| config.is_object())
        .cloned()
        .ok_or_else(|| "the daemon sent no config".to_owned())?;
    let meta = Meta::from_value(reply.get("meta").unwrap_or(&Value::Null));
    Ok(ConfigBundle { config, meta })
}

fn save_config(config: &Value) -> Result<Value, String> {
    let reply = ipc::config_set(config)?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(ipc::reply_error(&reply, "the daemon rejected the config"));
    }
    // The daemon answers with the effective config; fall back to what was sent if it doesn't.
    Ok(reply
        .get("config")
        .filter(|config| config.is_object())
        .cloned()
        .unwrap_or_else(|| config.clone()))
}

// ---------------------------------------------------------------- fixtures

/// `PUSHNOTE_TRAY_FIXTURE=/path/to/fixture.json`: run against canned daemon replies instead of
/// the socket, opening the settings window at launch. Used by the headless snapshot checks; a
/// normal run never sets it.
struct Fixture {
    status: Option<DaemonStatus>,
    config_get: Option<Result<ConfigBundle, String>>,
    pane: Option<Pane>,
}

fn fixture_from_env() -> Result<Option<Fixture>, String> {
    let Some(path) = std::env::var_os("PUSHNOTE_TRAY_FIXTURE") else {
        return Ok(None);
    };
    let raw = std::fs::read_to_string(&path)
        .map_err(|err| format!("can't read fixture {}: {err}", Path::new(&path).display()))?;
    let value: Value =
        serde_json::from_str(&raw).map_err(|err| format!("invalid fixture JSON: {err}"))?;

    let status = value.get("status").and_then(Value::as_object).map(|obj| {
        let count = |key: &str| {
            obj.get(key)
                .and_then(Value::as_u64)
                .unwrap_or(0)
                .min(u32::MAX as u64) as u32
        };
        DaemonStatus {
            reachable: obj.get("reachable").and_then(Value::as_bool).unwrap_or(true),
            state: obj
                .get("state")
                .and_then(Value::as_str)
                .unwrap_or("idle")
                .to_owned(),
            pending: count("pending"),
            failed: count("failed"),
        }
    });

    let config_get = match value.get("config_get") {
        Some(reply) if reply.get("ok").and_then(Value::as_bool) == Some(true) => {
            let config = reply
                .get("config")
                .filter(|config| config.is_object())
                .cloned()
                .ok_or_else(|| "fixture config_get has no config object".to_owned())?;
            let meta = Meta::from_value(reply.get("meta").unwrap_or(&Value::Null));
            Some(Ok(ConfigBundle { config, meta }))
        }
        Some(reply) => Some(Err(reply
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("the daemon couldn't load the config")
            .to_owned())),
        None => None,
    };

    let pane = match value.get("pane").and_then(Value::as_str) {
        Some("apps") => Some(Pane::Apps),
        Some("audio") => Some(Pane::Audio),
        Some("stt") => Some(Pane::Stt),
        Some("preview") => Some(Pane::Preview),
        Some(other) => return Err(format!("unknown fixture pane {other:?}")),
        None => None,
    };

    Ok(Some(Fixture { status, config_get, pane }))
}
