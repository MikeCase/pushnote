//! The pushnote daemon's protocol: one JSON line out, one JSON line back.
//!
//! On Linux it rides the Unix socket `$XDG_RUNTIME_DIR/pushnote.sock` (the same lookup the
//! daemon's `paths.runtime_base()` does). Windows has no Unix sockets here, so both sides talk
//! over TCP loopback `127.0.0.1:3946` (`$PUSHNOTE_IPC_PORT` overrides the port). The framing is
//! identical on both: one newline-terminated JSON request, one newline-terminated JSON reply.

use std::io::{BufRead, BufReader, Write};
use std::time::Duration;

use serde_json::{json, Value};

/// How long a single request may take before we call the daemon unresponsive.
const TIMEOUT: Duration = Duration::from_secs(2);
/// An update check asks GitHub before the daemon answers; a stalled network can take a while
/// to fail, and the daemon's own GitHub timeout is several seconds.
const UPDATE_CHECK_TIMEOUT: Duration = Duration::from_secs(30);
/// An update install downloads the release asset before it answers (and on Windows starts the
/// installer), so it can take far longer than an ordinary command.
const UPDATE_INSTALL_TIMEOUT: Duration = Duration::from_secs(300);

/// The daemon's TCP loopback port on Windows when `$PUSHNOTE_IPC_PORT` isn't set.
#[cfg(any(windows, test))]
pub const DEFAULT_IPC_PORT: u16 = 3946;

// ---------------------------------------------------------------- Unix socket (Linux/macOS)

#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
#[cfg(unix)]
use std::os::unix::net::UnixStream;
#[cfg(unix)]
use std::path::PathBuf;

/// `$PUSHNOTE_RUNTIME_DIR`, else `$XDG_RUNTIME_DIR`, else `/tmp/pushnote-<uid>` — the same
/// lookup the daemon's `paths.runtime_base()` does. Holds `pushnote.sock` and the tray's own
/// control socket.
#[cfg(unix)]
pub fn runtime_dir() -> PathBuf {
    env_dir("PUSHNOTE_RUNTIME_DIR")
        .or_else(|| env_dir("XDG_RUNTIME_DIR"))
        .unwrap_or_else(|| PathBuf::from(format!("/tmp/pushnote-{}", uid())))
}

/// The daemon's socket: `pushnote.sock` in the runtime directory.
#[cfg(unix)]
pub fn socket_path() -> PathBuf {
    runtime_dir().join("pushnote.sock")
}

#[cfg(unix)]
fn env_dir(name: &str) -> Option<PathBuf> {
    let raw = std::env::var_os(name)?;
    if raw.is_empty() {
        return None;
    }
    Some(PathBuf::from(raw))
}

#[cfg(unix)]
fn uid() -> u32 {
    std::fs::metadata("/proc/self")
        .map(|meta| meta.uid())
        .unwrap_or(1000)
}

// ---------------------------------------------------------------- TCP loopback (Windows)

/// Read a port number from an environment variable, falling back to `default` when it is unset,
/// blank, or not a valid non-zero u16.
#[cfg(windows)]
pub fn port_from_env(name: &str, default: u16) -> u16 {
    match std::env::var(name) {
        Ok(raw) => parse_port(&raw, default),
        Err(_) => default,
    }
}

/// Parse a port from text, falling back when it is blank, zero, or not a valid port.
#[cfg(any(windows, test))]
pub fn parse_port(raw: &str, default: u16) -> u16 {
    raw.trim()
        .parse::<u16>()
        .ok()
        .filter(|port| *port != 0)
        .unwrap_or(default)
}

/// The daemon's TCP loopback port on Windows: `$PUSHNOTE_IPC_PORT`, else 3946.
#[cfg(windows)]
pub fn ipc_port() -> u16 {
    port_from_env("PUSHNOTE_IPC_PORT", DEFAULT_IPC_PORT)
}

/// The daemon's loopback address on Windows.
#[cfg(windows)]
pub fn daemon_addr() -> std::net::SocketAddr {
    std::net::SocketAddr::from(([127, 0, 0, 1], ipc_port()))
}

// ---------------------------------------------------------------- requests

/// Send one command object to the daemon and return its reply object.
pub fn request(cmd: &Value) -> Result<Value, String> {
    request_with_timeout(cmd, TIMEOUT)
}

/// [`request`] with its own timeout, for commands whose answer waits on the network.
pub fn request_with_timeout(cmd: &Value, timeout: Duration) -> Result<Value, String> {
    let mut payload = serde_json::to_vec(cmd).map_err(|err| format!("bad command: {err}"))?;
    payload.push(b'\n');

    #[cfg(unix)]
    let stream = {
        let path = socket_path();
        let mut stream = UnixStream::connect(&path).map_err(|err| match err.kind() {
            std::io::ErrorKind::NotFound | std::io::ErrorKind::ConnectionRefused => {
                format!("daemon not running (no socket at {})", path.display())
            }
            _ => format!("can't reach the daemon at {}: {err}", path.display()),
        })?;
        let _ = stream.set_read_timeout(Some(timeout));
        let _ = stream.set_write_timeout(Some(timeout));
        stream
            .write_all(&payload)
            .map_err(|err| format!("could not write to the daemon: {err}"))?;
        stream
    };

    #[cfg(windows)]
    let stream = {
        let addr = daemon_addr();
        let mut stream = std::net::TcpStream::connect(addr).map_err(|err| match err.kind() {
            std::io::ErrorKind::ConnectionRefused | std::io::ErrorKind::TimedOut => {
                format!("daemon not running (nothing listening at {addr})")
            }
            _ => format!("can't reach the daemon at {addr}: {err}"),
        })?;
        let _ = stream.set_read_timeout(Some(timeout));
        let _ = stream.set_write_timeout(Some(timeout));
        stream
            .write_all(&payload)
            .map_err(|err| format!("could not write to the daemon: {err}"))?;
        stream
    };

    let mut reader = BufReader::new(stream);
    let mut reply = String::new();
    reader
        .read_line(&mut reply)
        .map_err(|err| format!("no answer from the daemon: {err}"))?;
    if reply.trim().is_empty() {
        return Err("empty response from the daemon".into());
    }
    let value: Value = serde_json::from_str(&reply)
        .map_err(|err| format!("invalid response from the daemon: {err}"))?;
    if !value.is_object() {
        return Err("invalid response from the daemon: not an object".into());
    }
    Ok(value)
}

/// `{"cmd":"status"}` — the reply object, or the reason it couldn't be fetched.
pub fn status() -> Result<Value, String> {
    request(&json!({ "cmd": "status" }))
}

/// `{"cmd":"config.get"}` — the reply object, or the reason it couldn't be fetched.
pub fn config_get() -> Result<Value, String> {
    request(&json!({ "cmd": "config.get" }))
}

/// `{"cmd":"config.set","config":...}` — the reply object, or the reason it couldn't be sent.
pub fn config_set(config: &Value) -> Result<Value, String> {
    request(&json!({ "cmd": "config.set", "config": config }))
}

/// `{"cmd":"retry"}` — the reply object, or the reason it couldn't be sent.
pub fn retry() -> Result<Value, String> {
    request(&json!({ "cmd": "retry" }))
}

/// `{"cmd":"toggle"}` — start, stop or cancel the in-flight note (what the hotkey sends).
pub fn toggle() -> Result<Value, String> {
    request(&json!({ "cmd": "toggle" }))
}

/// `{"cmd":"stt.models"}` — which models are cached, the latest download job, the cache folder.
pub fn stt_models() -> Result<Value, String> {
    request(&json!({ "cmd": "stt.models" }))
}

/// `{"cmd":"stt.download","model":...}` — start (or confirm) a model download.
pub fn stt_download(model: &str) -> Result<Value, String> {
    request(&json!({ "cmd": "stt.download", "model": model }))
}

/// `{"cmd":"update.check"}` — check GitHub Releases now; the answer waits on the network.
pub fn update_check() -> Result<Value, String> {
    request_with_timeout(&json!({ "cmd": "update.check" }), UPDATE_CHECK_TIMEOUT)
}

/// `{"cmd":"update.install"}` — download (and on Windows start) the pending update.
pub fn update_install() -> Result<Value, String> {
    request_with_timeout(&json!({ "cmd": "update.install" }), UPDATE_INSTALL_TIMEOUT)
}

/// The daemon's `error` field from a failed reply (`{"ok":false,"error":"..."}`), or a generic
/// message naming the command.
pub fn reply_error(reply: &Value, fallback: &str) -> String {
    reply
        .get("error")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| fallback.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_ports_with_a_sane_fallback() {
        assert_eq!(parse_port("4000", DEFAULT_IPC_PORT), 4000);
        assert_eq!(parse_port(" 4001 ", DEFAULT_IPC_PORT), 4001);
        assert_eq!(parse_port("", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
        assert_eq!(parse_port("   ", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
        assert_eq!(parse_port("0", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
        assert_eq!(parse_port("nope", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
        assert_eq!(parse_port("70000", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
        assert_eq!(parse_port("-1", DEFAULT_IPC_PORT), DEFAULT_IPC_PORT);
    }

    #[test]
    fn reply_error_prefers_the_daemons_message_and_falls_back() {
        assert_eq!(
            reply_error(
                &json!({"ok": false, "error": "  rate limited  "}),
                "fallback"
            ),
            "rate limited"
        );
        assert_eq!(
            reply_error(&json!({"ok": false, "error": "   "}), "fallback"),
            "fallback"
        );
        assert_eq!(reply_error(&json!({"ok": false}), "fallback"), "fallback");
        assert_eq!(
            reply_error(&json!({"ok": false, "error": 5}), "fallback"),
            "fallback"
        );
    }

    #[test]
    fn update_requests_use_their_own_network_timeouts() {
        assert!(UPDATE_CHECK_TIMEOUT > TIMEOUT);
        assert!(UPDATE_INSTALL_TIMEOUT >= UPDATE_CHECK_TIMEOUT);
    }
}
