//! pushnote-tray — the tray app for pushnote: a StatusNotifierItem (Linux) or notification-area
//! icon (Windows) with the daemon's status and actions, the Settings window and the recording
//! pill, all talking to the pushnote daemon (Unix socket on Linux, TCP loopback on Windows). The
//! daemon does the recording and STT; this process only watches and edits.
//!
//! Architecture: one background worker owns every daemon request (a status poll every 400 ms,
//! plus `config.get`, `config.set` and `retry` jobs sent from the tray and the window) and pushes
//! results into the app state, the tray menu and the recording overlay. The UI thread never
//! blocks on the daemon.

// Release Windows builds are GUI-subsystem executables: no console window opens for the tray (or
// the Settings window it owns), and closing a console can't kill it. Debug builds keep the
// console for Rune's headless tooling (`--snap`), tests and stderr diagnostics.
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

#[path = "../../theme.rs"]
mod theme;

mod config_model;
mod control;
mod hotkey;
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

use hotkey::Hotkey;
use model::{
    ConfigBundle, DaemonStatus, DownloadJob, DownloadState, HotkeyStatus, InstallResult, Meta,
    SttModel, SttModels, UpdateInfo,
};
use state::{Job, Pane, SaveState, State};

const WINDOW_TITLE: &str = "Pushnote Settings";
const WINDOW_SIZE: (f32, f32) = (820.0, 720.0);
const WINDOW_MIN: (f32, f32) = (720.0, 560.0);
/// How often the worker asks the daemon for its status.
const POLL_EVERY: Duration = Duration::from_millis(400);
/// How often the worker refreshes the model cache list while a download is running.
const STT_POLL_EVERY: Duration = Duration::from_millis(800);

/// Review states for `--scene NAME` (headless snapshots and the tooling CLI).
const SCENES: &[(&str, fn(&mut State))] = &[
    ("apps", |s| s.pane = Pane::Apps),
    ("audio", |s| s.pane = Pane::Audio),
    ("stt", |s| s.pane = Pane::Stt),
    ("preview", |s| s.pane = Pane::Preview),
    // Updates: never checked, up to date, an update available, checking, a failed check, an
    // install in flight, a Windows-style "installer started" reply, a Linux-style download with
    // its install command, and a failed install.
    ("updates", |s| s.pane = Pane::Updates),
    ("updates-current", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(false)));
    }),
    ("updates-available", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(true)));
    }),
    ("updates-checking", |s| {
        s.pane = Pane::Updates;
        s.updates.checking = true;
    }),
    ("updates-error", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Err("network error: timed out".into()));
    }),
    ("updates-installing", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(true)));
        s.updates.installing = true;
    }),
    ("updates-started", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(true)));
        s.on_install_result(Ok(InstallResult {
            version: "v0.2.3".into(),
            installing: true,
            downloaded: false,
            path: String::new(),
            command: String::new(),
        }));
    }),
    ("updates-downloaded", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(true)));
        s.on_install_result(Ok(InstallResult {
            version: "v0.2.3".into(),
            installing: false,
            downloaded: true,
            path: "/home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
            command: "sudo apt install /home/me/Downloads/Pushnote/pushnote_0.2.3_amd64.deb".into(),
        }));
    }),
    ("updates-install-error", |s| {
        s.pane = Pane::Updates;
        s.on_update_result(Ok(fixture_update(true)));
        s.on_install_result(Err(
            "checksum mismatch for pushnote_0.2.3_amd64.deb: expected 9f2c…, got 41ab…".into(),
        ));
    }),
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
    // Audio: keeping recordings (folder field live), and the threshold away from its default.
    ("audio-keep", |s| {
        s.pane = Pane::Audio;
        s.draft.keep_audio = true;
    }),
    ("audio-high", |s| {
        s.pane = Pane::Audio;
        s.set_speech_threshold(1200);
    }),
    ("audio-quiet", |s| {
        s.pane = Pane::Audio;
        s.set_speech_threshold(80);
    }),
    // Speech to text: an uncached model selected, a running download, a download for another
    // model, a finished one, a failed one, and a custom model id.
    ("stt-missing", |s| {
        s.pane = Pane::Stt;
        s.draft.stt_model.replace_text("medium");
        s.on_stt_models(Ok(fixture_stt_models(None)));
    }),
    ("stt-downloading", |s| {
        s.pane = Pane::Stt;
        s.draft.stt_model.replace_text("medium");
        s.on_stt_models(Ok(fixture_stt_models(Some((
            "medium",
            DownloadState::Downloading,
            None,
        )))));
    }),
    ("stt-other", |s| {
        s.pane = Pane::Stt;
        s.on_stt_models(Ok(fixture_stt_models(Some((
            "medium",
            DownloadState::Downloading,
            None,
        )))));
    }),
    ("stt-done", |s| {
        s.pane = Pane::Stt;
        s.draft.stt_model.replace_text("medium");
        s.on_stt_models(Ok(fixture_stt_models(Some((
            "medium",
            DownloadState::Done,
            None,
        )))));
    }),
    ("stt-error", |s| {
        s.pane = Pane::Stt;
        s.draft.stt_model.replace_text("medium");
        s.on_stt_models(Ok(fixture_stt_models(Some((
            "medium",
            DownloadState::Error,
            Some("HTTPSConnectionPool: read timed out"),
        )))));
    }),
    ("stt-custom", |s| {
        s.pane = Pane::Stt;
        s.draft.stt_model.replace_text("tiny-custom");
        s.on_stt_models(Ok(fixture_stt_models(None)));
    }),
    // Hotkey: the configured shortcut, the default, recording, a bare-key hint, disabled, an
    // invalid value, and a combination another app already owns.
    ("hotkey", |s| {
        s.pane = Pane::Hotkey;
        s.on_hotkey_status(HotkeyStatus::Active("Ctrl+Alt+N".into()));
    }),
    ("hotkey-default", |s| {
        s.pane = Pane::Hotkey;
        s.draft.hotkey_toggle.replace_text("Meta+Alt+N");
        s.on_hotkey_status(HotkeyStatus::Active("Meta+Alt+N".into()));
    }),
    ("hotkey-capturing", |s| {
        s.pane = Pane::Hotkey;
        s.on_hotkey_status(HotkeyStatus::Active("Ctrl+Alt+N".into()));
        s.start_hotkey_capture();
    }),
    ("hotkey-capturing-hint", |s| {
        s.pane = Pane::Hotkey;
        s.on_hotkey_status(HotkeyStatus::Active("Ctrl+Alt+N".into()));
        s.start_hotkey_capture();
        s.record_hotkey(hotkey::Mods::default(), "N");
    }),
    ("hotkey-disabled", |s| {
        s.pane = Pane::Hotkey;
        s.clear_hotkey();
        s.on_hotkey_status(HotkeyStatus::Disabled);
    }),
    ("hotkey-invalid", |s| {
        s.pane = Pane::Hotkey;
        s.draft.hotkey_toggle.replace_text("Ctrl+Nope");
        s.request_save();
    }),
    ("hotkey-unavailable", |s| {
        s.pane = Pane::Hotkey;
        s.on_hotkey_status(HotkeyStatus::Unavailable(
            "Ctrl+Alt+N is already taken by another app".into(),
        ));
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

/// A canned model cache for the review scenes: `large-v3-turbo` cached, the rest not.
fn fixture_stt_models(job: Option<(&str, DownloadState, Option<&str>)>) -> SttModels {
    let mut models = SttModels {
        models: vec![
            SttModel {
                id: "large-v3-turbo".into(),
                cached: true,
            },
            SttModel {
                id: "distil-large-v3".into(),
                cached: false,
            },
            SttModel {
                id: "medium".into(),
                cached: false,
            },
            SttModel {
                id: "small".into(),
                cached: false,
            },
        ],
        job: None,
        download_dir: "/home/me/.cache/huggingface/hub".into(),
    };
    if let Some((model, state, error)) = job {
        if state == DownloadState::Done
            && let Some(entry) = models.models.iter_mut().find(|entry| entry.id == model)
        {
            entry.cached = true;
        }
        models.job = Some(DownloadJob {
            model: model.into(),
            state,
            error: error.map(str::to_owned),
        });
    }
    models
}

/// A canned GitHub-release check for the review scenes: 0.2.2 installed, v0.2.3 available.
fn fixture_update(has_update: bool) -> UpdateInfo {
    let latest = if has_update { "v0.2.3" } else { "v0.2.2" };
    UpdateInfo {
        current: "0.2.2".into(),
        latest: latest.into(),
        has_update,
        pending: false,
        release_url: format!("https://github.com/MikeCase/pushnote/releases/tag/{latest}"),
        checked_at: "2026-12-23T14:05:07-06:00".into(),
    }
}

/// What the tray callback reads when its menu opens: the latest daemon status and the latest
/// global-shortcut grab state.
#[derive(Clone, Default)]
struct TrayShared {
    status: DaemonStatus,
    hotkey: HotkeyStatus,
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
    // to open its Settings window and exits. Fixture runs never touch the control channel.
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
    // The pushnote mark in the window's title bar, taskbar and window switcher. On Windows it
    // is the executable's own icon resource (embedded by build.rs, ID 1), so the taskbar and
    // shortcuts that point at the exe show the app icon too; elsewhere Rune takes the PNG.
    #[cfg(windows)]
    rune::set_app_icon_resource(1);
    #[cfg(not(windows))]
    if let Err(err) = rune::set_app_icon(model::APP_ICON_PNG.to_vec()) {
        eprintln!("pushnote-tray: couldn't set the window icon: {err}");
    }
    // X11 WM_CLASS / Wayland app_id for the Settings window (Rune defaults to "rune").
    rune::set_app_id("pushnote");
    let (jobs_tx, jobs_rx) = mpsc::channel::<Job>();
    // The global shortcut listener: it owns the native grab (X11 connection or Win32 hotkey
    // registration) and reports its state through the jobs channel. Fixture runs never touch it.
    let hotkey_listener = if fixture.is_none() {
        Some(hotkey::spawn(jobs_tx.clone()))
    } else {
        None
    };
    let hotkey_for_quit = hotkey_listener.clone();
    rune::run_windows_with(RunOptions { accessory: true }, move |_displays| {
        let mut state = State::new(jobs_tx.clone());
        if let Some(fixture) = &fixture {
            if let Some(status) = &fixture.status {
                state.on_status(status.clone());
            }
            if let Some(result) = &fixture.config_get {
                state.on_loaded(result.clone());
            }
            if let Some(result) = &fixture.stt_models {
                state.on_stt_models(result.clone());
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
            let hotkey = hotkey_listener.expect("the hotkey listener starts outside fixture mode");
            let tray_slot: Arc<Mutex<Option<Tray>>> = Arc::new(Mutex::new(None));
            let shared: Arc<Mutex<TrayShared>> = Arc::new(Mutex::new(TrayShared::default()));
            start_tray(
                app_handle.clone(),
                jobs_tx.clone(),
                tray_slot.clone(),
                shared.clone(),
                hotkey.clone(),
            );
            if let Some(listener) = listener {
                control::serve(listener, jobs_tx.clone(), app_handle.clone(), hotkey.clone());
            }
            spawn_worker(app_handle, jobs_rx, tray_slot, shared, pill, hotkey);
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
    // Tray quit: release the shortcut (ungrab the key / unregister the hotkey).
    if let Some(hotkey) = hotkey_for_quit {
        hotkey.stop();
    }
    if owner {
        control::cleanup();
    }
}

/// Closing the settings window hides it; the tray keeps running and the next open reloads.
fn settings_closed(s: &mut State, _tx: &mut Tx) {
    s.field_errors.clear();
    s.cancel_hotkey_capture();
    if matches!(s.save, SaveState::Saved | SaveState::Failed(_)) {
        s.save = SaveState::Idle;
    }
}

// ---------------------------------------------------------------- tray

fn start_tray(
    app: AppHandle<State>,
    jobs: Sender<Job>,
    tray_slot: Arc<Mutex<Option<Tray>>>,
    shared: Arc<Mutex<TrayShared>>,
    hotkey: Hotkey,
) {
    let spec = TraySpec::new("pushnote-tray", "Pushnote", model::tray_icon(false))
        .icon_name(model::ICON_IDLE)
        .tooltip("Pushnote")
        .menu(model::tray_menu(
            &DaemonStatus::default(),
            &HotkeyStatus::Unknown,
        ));
    let jobs_for_cb = jobs.clone();
    let slot_for_cb = tray_slot.clone();
    let shared_for_cb = shared.clone();
    let hotkey_for_cb = hotkey.clone();
    let result = Tray::new(spec, move |event| match event {
        TrayEvent::Activate { .. } => {
            let _ = jobs_for_cb.send(Job::OpenSettings);
        }
        TrayEvent::MenuOpened => {
            // Rebuild from the latest status and grab state so the menu is never stale.
            let shared = shared_for_cb
                .lock()
                .map(|guard| guard.clone())
                .unwrap_or_default();
            if let Ok(guard) = slot_for_cb.lock()
                && let Some(tray) = guard.as_ref()
            {
                tray.set_menu(model::tray_menu(&shared.status, &shared.hotkey));
            }
        }
        TrayEvent::Menu(id) => match id.as_str() {
            "settings" => {
                let _ = jobs_for_cb.send(Job::OpenSettings);
            }
            "update" => {
                // The "Update available" menu item opens Settings on the Updates pane.
                let _ = jobs_for_cb.send(Job::OpenSettingsUpdate);
            }
            "retry" => {
                let _ = jobs_for_cb.send(Job::Retry);
            }
            "quit" => {
                // Release the shortcut (ungrab the key / unregister the hotkey) before exiting.
                hotkey_for_cb.stop();
                app.quit();
            }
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
    shared: Arc<Mutex<TrayShared>>,
    pill: OverlayHandle<pill::Pill>,
    hotkey: Hotkey,
) {
    let worker = Worker {
        app,
        tray,
        shared,
        pill,
        hotkey,
        hotkey_status: HotkeyStatus::Unknown,
        hotkey_known: false,
        ever_reachable: false,
        last: DaemonStatus::default(),
        recording_since: None,
        shown_seconds: None,
        next_models: None,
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
    shared: Arc<Mutex<TrayShared>>,
    pill: OverlayHandle<pill::Pill>,
    /// Steers the shortcut listener (grab a new accelerator, or stop).
    hotkey: Hotkey,
    /// The listener's last reported grab state (for the tray menu and tooltip).
    hotkey_status: HotkeyStatus,
    /// True once the daemon's configured shortcut has been handed to the listener.
    hotkey_known: bool,
    /// True once a status poll has seen the daemon reachable (so a later return is a restart).
    ever_reachable: bool,
    last: DaemonStatus,
    recording_since: Option<Instant>,
    shown_seconds: Option<u64>,
    /// When to ask the daemon for the model cache list again while a download is running.
    next_models: Option<Instant>,
}

impl Worker {
    fn run(mut self, rx: Receiver<Job>) {
        // Learn the configured shortcut before Settings is ever opened.
        self.sync_hotkey_from_daemon();
        let mut next_poll = Instant::now();
        loop {
            let now = Instant::now();
            let wake = match self.next_models {
                Some(models) => models.min(next_poll),
                None => next_poll,
            };
            let wait = wake.saturating_duration_since(now);
            match rx.recv_timeout(wait) {
                Ok(job) => {
                    self.handle_job(job);
                    // After any job, refresh the status right away.
                    next_poll = Instant::now();
                }
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => break,
            }
            // Model cache polling: only scheduled while a download job is running (about every
            // 800 ms), so the worker sleeps between status polls otherwise.
            if self.next_models.is_some_and(|at| Instant::now() >= at) {
                self.refresh_stt_models();
            }
            if Instant::now() >= next_poll {
                let status = DaemonStatus::fetch();
                self.tick(&status);
                next_poll = Instant::now() + POLL_EVERY;
            }
        }
    }

    /// Ask the daemon which models are cached, push the answer to the window, and keep polling
    /// every 800 ms while a download job is running (one last check after it finishes).
    fn refresh_stt_models(&mut self) {
        let result = load_stt_models();
        let downloading = result
            .as_ref()
            .ok()
            .and_then(|models| models.job.as_ref())
            .is_some_and(|job| job.state == DownloadState::Downloading);
        self.app.update(move |s, _| s.on_stt_models(result));
        self.next_models = if downloading {
            Some(Instant::now() + STT_POLL_EVERY)
        } else {
            None
        };
    }

    /// Read the shortcut the daemon has configured and hand it to the shortcut listener.
    fn sync_hotkey_from_daemon(&mut self) {
        if let Ok(bundle) = load_bundle() {
            self.apply_hotkey(&bundle.config);
        }
    }

    fn apply_hotkey(&mut self, config: &Value) {
        self.set_hotkey(model::hotkey_from_config(config));
    }

    fn set_hotkey(&mut self, accelerator: String) {
        self.hotkey.set(&accelerator);
        self.hotkey_known = true;
        // Keep the recording pill's "to stop" hint in step with the shortcut.
        let hint = accelerator;
        self.pill.update(move |p, _| p.hotkey = hint.clone());
    }

    /// Tray "Settings…" (or the desktop entry): open the Settings window, or bring it forward
    /// with its edits. `pane` selects a pane (the tray's "Update available" item opens
    /// Settings → Updates); `None` keeps the current pane.
    fn open_settings(&mut self, pane: Option<Pane>) {
        if self.app.is_visible() {
            if let Some(pane) = pane {
                self.app.update(move |s, _| s.show_pane(pane));
            }
            self.app.open();
            return;
        }
        let result = load_bundle();
        let hotkey = result
            .as_ref()
            .ok()
            .map(|bundle| model::hotkey_from_config(&bundle.config));
        self.app.update(move |s, _| {
            s.on_loaded(result);
            if let Some(pane) = pane {
                s.show_pane(pane);
            }
        });
        self.app.open();
        if let Some(accelerator) = hotkey {
            self.set_hotkey(accelerator);
            self.refresh_stt_models();
        }
    }

    fn handle_job(&mut self, job: Job) {
        match job {
            Job::OpenSettings => self.open_settings(None),
            Job::OpenSettingsUpdate => self.open_settings(Some(Pane::Updates)),
            Job::Reload => {
                let result = load_bundle();
                let hotkey = result
                    .as_ref()
                    .ok()
                    .map(|bundle| model::hotkey_from_config(&bundle.config));
                self.app.update(move |s, _| s.on_loaded(result));
                if let Some(accelerator) = hotkey {
                    self.set_hotkey(accelerator);
                    self.refresh_stt_models();
                }
            }
            Job::Save(config) => {
                let result = save_config(&config);
                let hotkey = result
                    .as_ref()
                    .ok()
                    .map(|saved| model::hotkey_from_config(saved));
                let saved = result.is_ok();
                self.app.update(move |s, _| s.on_saved(result));
                // The save applied: grab the new shortcut right away (empty = ungrab).
                if let Some(accelerator) = hotkey {
                    self.set_hotkey(accelerator);
                }
                if saved {
                    self.refresh_stt_models();
                }
            }
            Job::Retry => {
                if let Err(err) = ipc::retry() {
                    eprintln!("pushnote-tray: retry failed: {err}");
                }
            }
            Job::FetchSttModels => self.refresh_stt_models(),
            Job::DownloadModel(model) => {
                let result = download_model(&model);
                self.app.update(move |s, _| s.on_download_result(&model, result));
                // Refresh the cache list and job right away; if it is downloading, keep polling.
                self.refresh_stt_models();
            }
            Job::CheckUpdate => {
                let result = check_update();
                self.app.update(move |s, _| s.on_update_result(result));
            }
            Job::InstallUpdate => {
                let result = install_update();
                self.app.update(move |s, _| s.on_install_result(result));
            }
            Job::Toggle => match ipc::toggle() {
                Ok(reply) => {
                    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
                        eprintln!(
                            "pushnote-tray: hotkey toggle failed: {}",
                            ipc::reply_error(&reply, "the daemon refused toggle")
                        );
                    }
                }
                Err(err) => eprintln!("pushnote-tray: hotkey toggle failed: {err}"),
            },
            Job::HotkeyStatus(status) => {
                self.hotkey_status = status.clone();
                if let Ok(mut guard) = self.shared.lock() {
                    guard.hotkey = status.clone();
                }
                if let Ok(guard) = self.tray.lock()
                    && let Some(tray) = guard.as_ref()
                {
                    tray.set_menu(model::tray_menu(&self.last, &self.hotkey_status));
                    tray.set_tooltip(model::tray_tooltip(&self.last, &self.hotkey_status));
                }
                let for_state = status.clone();
                self.app.update(move |s, _| s.on_hotkey_status(for_state.clone()));
            }
        }
    }

    fn tick(&mut self, status: &DaemonStatus) {
        // A return after the daemon had been seen reachable is a restart: re-read its config.
        let regained = status.reachable && !self.last.reachable && self.ever_reachable;
        if status.reachable {
            self.ever_reachable = true;
        }
        if status != &self.last {
            self.last = status.clone();
            if let Ok(mut guard) = self.shared.lock() {
                guard.status = status.clone();
            }
            let icon_name = if status.recording() {
                model::ICON_RECORDING
            } else {
                model::ICON_IDLE
            };
            if let Ok(guard) = self.tray.lock()
                && let Some(tray) = guard.as_ref()
            {
                tray.set_menu(model::tray_menu(status, &self.hotkey_status));
                tray.set_tooltip(model::tray_tooltip(status, &self.hotkey_status));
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
        // The daemon just came up (or restarted, or was unreachable at launch): pick up the
        // shortcut it has configured now.
        if status.reachable && (regained || !self.hotkey_known) {
            self.sync_hotkey_from_daemon();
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

fn load_stt_models() -> Result<SttModels, String> {
    let reply = ipc::stt_models()?;
    SttModels::from_reply(&reply)
}

fn download_model(model: &str) -> Result<DownloadJob, String> {
    let reply = ipc::stt_download(model)?;
    model::download_from_reply(&reply)
}

/// Check GitHub Releases through the daemon. Failures (socket, timeout, daemon error) come back
/// as the message shown in Settings and logged here.
fn check_update() -> Result<UpdateInfo, String> {
    let result = match ipc::update_check() {
        Ok(reply) => model::check_from_reply(&reply),
        Err(err) => Err(err),
    };
    if let Err(err) = &result {
        eprintln!("pushnote-tray: update check failed: {err}");
    }
    result
}

/// Download (and on Windows start) the pending update through the daemon.
fn install_update() -> Result<InstallResult, String> {
    let result = match ipc::update_install() {
        Ok(reply) => model::install_from_reply(&reply),
        Err(err) => Err(err),
    };
    if let Err(err) = &result {
        eprintln!("pushnote-tray: update install failed: {err}");
    }
    result
}

// ---------------------------------------------------------------- fixtures

/// `PUSHNOTE_TRAY_FIXTURE=/path/to/fixture.json`: run against canned daemon replies instead of
/// the socket, opening the settings window at launch. Used by the headless snapshot checks; a
/// normal run never sets it.
struct Fixture {
    status: Option<DaemonStatus>,
    config_get: Option<Result<ConfigBundle, String>>,
    stt_models: Option<Result<SttModels, String>>,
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
            update: model::parse_update_status(obj.get("update")),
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

    let stt_models = value.get("stt_models").map(SttModels::from_reply);

    let pane = match value.get("pane").and_then(Value::as_str) {
        Some("apps") => Some(Pane::Apps),
        Some("hotkey") => Some(Pane::Hotkey),
        Some("audio") => Some(Pane::Audio),
        Some("stt") => Some(Pane::Stt),
        Some("preview") => Some(Pane::Preview),
        Some("updates") => Some(Pane::Updates),
        Some(other) => return Err(format!("unknown fixture pane {other:?}")),
        None => None,
    };

    Ok(Some(Fixture {
        status,
        config_get,
        stt_models,
        pane,
    }))
}
