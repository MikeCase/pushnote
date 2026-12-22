//! One tray per session: the tray listens on `pushnote-tray.sock` next to the daemon's socket.
//! A second `pushnote-tray` (from the desktop entry, or `pushnote-tray --settings`) sends
//! `settings` to the running one and exits, so the launcher opens the existing window instead
//! of adding a second tray icon.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::mpsc::Sender;

use rune::AppHandle;

use crate::State;
use crate::hotkey::Hotkey;
use crate::ipc;
use crate::state::Job;

pub enum Claim {
    /// This process owns the socket and should serve requests on `listener`.
    Owner(UnixListener),
    /// Another tray answered and was asked to open its Settings window; this process can exit.
    HandedOver,
    /// No usable socket (the tray still runs; it just can't be reached from outside).
    Unavailable,
}

/// The tray's control socket: `pushnote-tray.sock` in the runtime directory.
pub fn socket_path() -> PathBuf {
    ipc::runtime_dir().join("pushnote-tray.sock")
}

/// Become the session's tray, or hand over to the one already running.
pub fn claim() -> Claim {
    let path = socket_path();
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(listener) = UnixListener::bind(&path) {
        return Claim::Owner(listener);
    }
    // Either another tray owns it, or a stale socket file is left over from a crash.
    if send("settings").is_ok() {
        return Claim::HandedOver;
    }
    let _ = std::fs::remove_file(&path);
    match UnixListener::bind(&path) {
        Ok(listener) => Claim::Owner(listener),
        Err(_) => Claim::Unavailable,
    }
}

/// Send one command line ("settings" or "quit") to the running tray.
pub fn send(command: &str) -> Result<(), String> {
    let mut stream = UnixStream::connect(socket_path()).map_err(|err| err.to_string())?;
    stream
        .write_all(command.as_bytes())
        .and_then(|_| stream.write_all(b"\n"))
        .map_err(|err| err.to_string())
}

/// Answer commands on the UI thread's behalf: `settings` opens the window (reloading the config
/// when it isn't already open), `quit` ends the tray (ungrabbing the hotkey first).
pub fn serve(listener: UnixListener, jobs: Sender<Job>, app: AppHandle<State>, hotkey: Hotkey) {
    let spawned = std::thread::Builder::new()
        .name("pushnote-tray-control".into())
        .spawn(move || {
            for stream in listener.incoming() {
                let Ok(stream) = stream else { continue };
                let mut command = String::new();
                let _ = BufReader::new(stream).read_line(&mut command);
                match command.trim() {
                    "quit" | "stop" => {
                        hotkey.stop();
                        app.quit();
                    }
                    _ => {
                        let _ = jobs.send(Job::OpenSettings);
                    }
                }
            }
        });
    if let Err(err) = spawned {
        eprintln!("pushnote-tray: couldn't listen for other launches: {err}");
    }
}
