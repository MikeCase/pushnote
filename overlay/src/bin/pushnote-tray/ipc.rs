//! The pushnote daemon's unix-socket protocol: one JSON line out, one JSON line back.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::time::Duration;

use serde_json::{json, Value};

/// How long a single request may take before we call the daemon unresponsive.
const TIMEOUT: Duration = Duration::from_secs(2);

/// `$PUSHNOTE_RUNTIME_DIR`, else `$XDG_RUNTIME_DIR`, else `/tmp/pushnote-<uid>` — the same
/// lookup the daemon's `paths.runtime_base()` does. Holds `pushnote.sock` and the tray's own
/// control socket.
pub fn runtime_dir() -> PathBuf {
    env_dir("PUSHNOTE_RUNTIME_DIR")
        .or_else(|| env_dir("XDG_RUNTIME_DIR"))
        .unwrap_or_else(|| PathBuf::from(format!("/tmp/pushnote-{}", uid())))
}

/// The daemon's socket: `pushnote.sock` in the runtime directory.
pub fn socket_path() -> PathBuf {
    runtime_dir().join("pushnote.sock")
}

fn env_dir(name: &str) -> Option<PathBuf> {
    let raw = std::env::var_os(name)?;
    if raw.is_empty() {
        return None;
    }
    Some(PathBuf::from(raw))
}

fn uid() -> u32 {
    std::fs::metadata("/proc/self")
        .map(|meta| meta.uid())
        .unwrap_or(1000)
}

/// Send one command object to the daemon and return its reply object.
pub fn request(cmd: &Value) -> Result<Value, String> {
    let path = socket_path();
    let mut stream = UnixStream::connect(&path).map_err(|err| match err.kind() {
        std::io::ErrorKind::NotFound | std::io::ErrorKind::ConnectionRefused => {
            format!("daemon not running (no socket at {})", path.display())
        }
        _ => format!("can't reach the daemon at {}: {err}", path.display()),
    })?;
    let _ = stream.set_read_timeout(Some(TIMEOUT));
    let _ = stream.set_write_timeout(Some(TIMEOUT));

    let mut payload = serde_json::to_vec(cmd).map_err(|err| format!("bad command: {err}"))?;
    payload.push(b'\n');
    stream
        .write_all(&payload)
        .map_err(|err| format!("could not write to the daemon: {err}"))?;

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
