//! One tray per session. On Linux the tray listens on `pushnote-tray.sock` next to the daemon's
//! socket; on Windows it listens on TCP loopback `127.0.0.1:3945` (`$PUSHNOTE_CONTROL_PORT`
//! overrides the port). A second `pushnote-tray` (from the desktop entry, or
//! `pushnote-tray --settings`) sends `settings` to the running one and exits, so the launcher
//! opens the existing window instead of adding a second tray icon.

use std::io::{BufRead, BufReader, Write};
use std::sync::mpsc::Sender;

use rune::AppHandle;

use crate::hotkey::Hotkey;
use crate::state::Job;
use crate::State;

#[cfg(unix)]
pub type Listener = std::os::unix::net::UnixListener;
#[cfg(windows)]
pub type Listener = std::net::TcpListener;

/// The tray's control channel on Windows when `$PUSHNOTE_CONTROL_PORT` isn't set.
#[cfg(any(windows, test))]
pub const DEFAULT_CONTROL_PORT: u16 = 3945;

pub enum Claim {
    /// This process owns the listener and should serve requests on it.
    Owner(Listener),
    /// Another tray answered and was asked to open its Settings window; this process can exit.
    HandedOver,
    /// No usable listener (the tray still runs; it just can't be reached from outside).
    Unavailable,
}

// ---------------------------------------------------------------- Unix socket (Linux/macOS)

/// The tray's control socket: `pushnote-tray.sock` in the runtime directory.
#[cfg(unix)]
pub fn socket_path() -> std::path::PathBuf {
    crate::ipc::runtime_dir().join("pushnote-tray.sock")
}

/// Become the session's tray, or hand over to the one already running.
#[cfg(unix)]
pub fn claim() -> Claim {
    let path = socket_path();
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(listener) = std::os::unix::net::UnixListener::bind(&path) {
        return Claim::Owner(listener);
    }
    // Either another tray owns it, or a stale socket file is left over from a crash.
    if send("settings").is_ok() {
        return Claim::HandedOver;
    }
    let _ = std::fs::remove_file(&path);
    match std::os::unix::net::UnixListener::bind(&path) {
        Ok(listener) => Claim::Owner(listener),
        Err(_) => Claim::Unavailable,
    }
}

/// Send one command line ("settings" or "quit") to the running tray.
#[cfg(unix)]
pub fn send(command: &str) -> Result<(), String> {
    let mut stream =
        std::os::unix::net::UnixStream::connect(socket_path()).map_err(|err| err.to_string())?;
    stream
        .write_all(command.as_bytes())
        .and_then(|_| stream.write_all(b"\n"))
        .map_err(|err| err.to_string())
}

/// Remove the socket file on exit.
#[cfg(unix)]
pub fn cleanup() {
    let _ = std::fs::remove_file(socket_path());
}

// ---------------------------------------------------------------- TCP loopback (Windows)

/// The tray's control channel port on Windows: `$PUSHNOTE_CONTROL_PORT`, else 3945.
#[cfg(windows)]
pub fn control_port() -> u16 {
    crate::ipc::port_from_env("PUSHNOTE_CONTROL_PORT", DEFAULT_CONTROL_PORT)
}

#[cfg(windows)]
fn control_addr() -> std::net::SocketAddr {
    std::net::SocketAddr::from(([127, 0, 0, 1], control_port()))
}

/// Become the session's tray, or hand over to the one already running. Windows frees a closed
/// port with the process, so there is no stale file to clean up: a failed bind is either the
/// running tray or another program, and only a real `ok` handshake counts as the former.
#[cfg(windows)]
pub fn claim() -> Claim {
    let addr = control_addr();
    if let Ok(listener) = std::net::TcpListener::bind(addr) {
        return Claim::Owner(listener);
    }
    if send("settings").is_ok() {
        return Claim::HandedOver;
    }
    match std::net::TcpListener::bind(addr) {
        Ok(listener) => Claim::Owner(listener),
        Err(_) => Claim::Unavailable,
    }
}

/// Send one command line ("settings" or "quit") to the running tray and wait for its `ok`
/// acknowledgement, so an unrelated program holding the port isn't mistaken for the tray.
#[cfg(windows)]
pub fn send(command: &str) -> Result<(), String> {
    let mut stream = std::net::TcpStream::connect(control_addr()).map_err(|err| err.to_string())?;
    let _ = stream.set_read_timeout(Some(std::time::Duration::from_millis(1000)));
    let _ = stream.set_write_timeout(Some(std::time::Duration::from_millis(1000)));
    stream
        .write_all(command.as_bytes())
        .and_then(|_| stream.write_all(b"\n"))
        .and_then(|_| stream.flush())
        .map_err(|err| err.to_string())?;
    let mut reply = String::new();
    BufReader::new(&stream)
        .read_line(&mut reply)
        .map_err(|err| err.to_string())?;
    if reply.trim() == "ok" {
        Ok(())
    } else {
        Err("no reply from the running tray".into())
    }
}

/// Nothing to clean up on Windows: closing the process releases the port.
#[cfg(windows)]
pub fn cleanup() {}

// ---------------------------------------------------------------- serving

/// Answer commands on the UI thread's behalf: `settings` opens the window (reloading the config
/// when it isn't already open), `quit` ends the tray (ungrabbing the hotkey first).
pub fn serve(listener: Listener, jobs: Sender<Job>, app: AppHandle<State>, hotkey: Hotkey) {
    let spawned = std::thread::Builder::new()
        .name("pushnote-tray-control".into())
        .spawn(move || {
            for stream in listener.incoming() {
                let Ok(stream) = stream else { continue };
                #[cfg(windows)]
                let mut stream = stream;
                let mut command = String::new();
                let _ = BufReader::new(&stream).read_line(&mut command);
                #[cfg(windows)]
                {
                    let _ = stream.write_all(b"ok\n");
                    let _ = stream.flush();
                }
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn control_and_daemon_ports_are_distinct_loopback_defaults() {
        assert_eq!(DEFAULT_CONTROL_PORT, 3945);
        assert_eq!(crate::ipc::DEFAULT_IPC_PORT, 3946);
        assert_ne!(DEFAULT_CONTROL_PORT, crate::ipc::DEFAULT_IPC_PORT);
        assert_eq!(crate::ipc::parse_port("4123", DEFAULT_CONTROL_PORT), 4123);
    }
}
