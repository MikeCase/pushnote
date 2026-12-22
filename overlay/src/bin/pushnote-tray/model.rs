//! Data shared by the tray, the settings window and the recording pill: what the daemon last
//! said, the metadata that describes its config, and how that turns into tray menu entries.

use rune::{TrayIcon, TrayItem};
use serde_json::Value;

use crate::ipc;

/// What the daemon last told us. `reachable: false` means the socket didn't answer.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DaemonStatus {
    pub reachable: bool,
    pub state: String,
    pub pending: u32,
    pub failed: u32,
}

impl Default for DaemonStatus {
    fn default() -> Self {
        Self {
            reachable: false,
            state: String::new(),
            pending: 0,
            failed: 0,
        }
    }
}

impl DaemonStatus {
    /// Ask the daemon; any failure (no socket, timeout, bad reply) reads as "not running".
    pub fn fetch() -> Self {
        let Ok(reply) = ipc::status() else {
            return Self::default();
        };
        if reply.get("ok").and_then(Value::as_bool) != Some(true) {
            return Self::default();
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
        Self {
            reachable: true,
            state,
            pending: count("pending"),
            failed: count("failed"),
        }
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

/// What the daemon says about itself and the choices it offers for the config.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Meta {
    pub version: String,
    pub config_path: String,
    pub sinks: Vec<NamedId>,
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
                            let label = item
                                .get("label")
                                .and_then(Value::as_str)
                                .map(str::trim)
                                .filter(|label| !label.is_empty())
                                .unwrap_or(id);
                            Some(NamedId {
                                id: id.to_owned(),
                                label: label.to_owned(),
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
        Self {
            version: text(value, "version"),
            config_path: text(value, "config_path"),
            sinks: named("sinks"),
            audio_sources: named("audio_sources"),
            stt_models: strings("stt_models"),
            stt_devices: strings("stt_devices"),
            stt_compute_types: strings("stt_compute_types"),
            preview_modes: strings("preview_modes"),
        }
    }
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

/// Tray menu for a status: a disabled status line (plus a queue line when there is one), then
/// the actions.
pub fn tray_menu(status: &DaemonStatus) -> Vec<TrayItem> {
    let mut items = vec![TrayItem::action("status", status.summary()).enabled(false)];
    if let Some(queued) = status.queued_text() {
        items.push(TrayItem::action("queued", queued).enabled(false));
    }
    items.push(TrayItem::Separator);
    items.push(TrayItem::action("settings", "Settings…"));
    items.push(TrayItem::action("retry", "Retry queued notes"));
    items.push(TrayItem::Separator);
    items.push(TrayItem::action("quit", "Quit tray"));
    items
}

pub fn tray_tooltip(status: &DaemonStatus) -> String {
    match status.queued_text() {
        Some(queued) => format!("{} · {queued}", status.summary()),
        None => status.summary(),
    }
}

// ---------------------------------------------------------------- tray icon

/// Freedesktop icon names: KDE draws the theme's symbolic icon in the panel's own colour, so
/// the tray stays legible on light and dark panels alike. The pixel glyph below is the fallback
/// for hosts that don't know the name (and what macOS's template image uses).
pub const ICON_IDLE: &str = "audio-input-microphone-symbolic";
pub const ICON_RECORDING: &str = "media-record-symbolic";

/// A 22 px microphone with a 44 px (2x) companion, as a monochrome template image.
pub fn tray_icon() -> TrayIcon {
    TrayIcon::rgba(22, 22, mic_pixels(22))
        .with_rgba(44, 44, mic_pixels(44))
        .point_size(22.0, 22.0)
        .template(true)
}

/// A microphone glyph drawn in a 22-unit design box: capsule grille, cradle arc, stem. Straight
/// (not premultiplied) RGBA, white, 4×4 supersampled so the small sizes stay crisp.
pub fn mic_pixels(size: u32) -> Vec<u8> {
    let mut pixels = vec![0u8; (size * size * 4) as usize];
    let unit = size as f32 / 22.0;
    for y in 0..size {
        for x in 0..size {
            let mut hits = 0u32;
            for sy in 0..4 {
                for sx in 0..4 {
                    let px = (x as f32 + (sx as f32 + 0.5) / 4.0) / unit;
                    let py = (y as f32 + (sy as f32 + 0.5) / 4.0) / unit;
                    if mic_inside(px, py) {
                        hits += 1;
                    }
                }
            }
            let alpha = ((hits as f32 / 16.0) * 255.0).round() as u8;
            let at = ((y * size + x) * 4) as usize;
            pixels[at..at + 4].copy_from_slice(&[255, 255, 255, alpha]);
        }
    }
    pixels
}

fn mic_inside(x: f32, y: f32) -> bool {
    // Capsule grille: x 6.9..15.1, y 2.1..10.9.
    if sd_round_rect(x, y, 11.0, 6.5, 4.1, 4.4, 4.1) <= 0.0 {
        return true;
    }
    // Cradle: lower half of a ring around (11, 10.1), radius 6.9, 1.9 wide with round ends.
    let (cx, cy, r) = (11.0f32, 10.1f32, 6.9f32);
    let (dx, dy) = (x - cx, y - cy);
    let arc_dist = if dy >= 0.0 {
        ((dx * dx + dy * dy).sqrt() - r).abs()
    } else {
        let left = ((x - (cx - r)).powi(2) + (y - cy).powi(2)).sqrt();
        let right = ((x - (cx + r)).powi(2) + (y - cy).powi(2)).sqrt();
        left.min(right)
    };
    if arc_dist <= 0.95 {
        return true;
    }
    // Stem.
    sd_segment(x, y, 11.0, 16.9, 11.0, 19.5) <= 0.95
}

fn sd_round_rect(px: f32, py: f32, cx: f32, cy: f32, half_w: f32, half_h: f32, r: f32) -> f32 {
    let qx = (px - cx).abs() - (half_w - r);
    let qy = (py - cy).abs() - (half_h - r);
    let outside = (qx.max(0.0).powi(2) + qy.max(0.0).powi(2)).sqrt();
    outside + qx.max(qy).min(0.0) - r
}

fn sd_segment(px: f32, py: f32, ax: f32, ay: f32, bx: f32, by: f32) -> f32 {
    let (abx, aby) = (bx - ax, by - ay);
    let t = (((px - ax) * abx + (py - ay) * aby) / (abx * abx + aby * aby)).clamp(0.0, 1.0);
    ((px - (ax + t * abx)).powi(2) + (py - (ay + t * aby)).powi(2)).sqrt()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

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
            tray_tooltip(&recording),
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
            ids(&tray_menu(&down)),
            ["status", "settings", "retry", "quit"]
        );
        let busy = DaemonStatus {
            reachable: true,
            state: "recording".into(),
            pending: 1,
            failed: 0,
        };
        assert_eq!(
            ids(&tray_menu(&busy)),
            ["status", "queued", "settings", "retry", "quit"]
        );
    }

    #[test]
    fn meta_parses_choices_and_falls_back_to_ids() {
        let meta = Meta::from_value(&json!({
            "version": "0.1.0",
            "config_path": "/home/me/.config/pushnote/config.toml",
            "sinks": [{"id": "notecraft", "label": "Notecraft"}, {"id": "anchor"}, {"id": "", "label": "skip"}],
            "available_sinks": ["anchor", "notecraft"],
            "audio_sources": [{"id": "alsa_input.usb-x", "label": "USB Mic Mono"}],
            "stt_models": ["large-v3-turbo", "small"],
            "stt_devices": ["cuda", "cpu"],
            "stt_compute_types": ["float16", "int8"],
            "preview_modes": ["overlay", "auto", "kdialog", "none"]
        }));
        assert_eq!(meta.version, "0.1.0");
        assert_eq!(meta.sinks.len(), 2);
        assert_eq!(
            meta.sinks[1],
            NamedId {
                id: "anchor".into(),
                label: "anchor".into()
            }
        );
        assert_eq!(meta.audio_sources[0].label, "USB Mic Mono");
        assert_eq!(meta.stt_devices, ["cuda", "cpu"]);
        assert_eq!(meta.preview_modes.len(), 4);
        assert_eq!(Meta::from_value(&json!({})), Meta::default());
    }

    #[test]
    fn mic_icon_has_ink_centred_and_clear_edges() {
        let pixels = mic_pixels(22);
        assert_eq!(pixels.len(), 22 * 22 * 4);
        let alpha_at = |x: u32, y: u32| pixels[((y * 22 + x) * 4 + 3) as usize];
        assert_eq!(alpha_at(0, 0), 0, "corners stay clear");
        assert_eq!(alpha_at(21, 21), 0);
        assert!(alpha_at(11, 6) > 200, "the grille is solid");
        assert!(alpha_at(4, 10) > 200, "the cradle reaches the left side");
        assert!(alpha_at(11, 18) > 200, "the stem is solid");
        assert_eq!(alpha_at(11, 1), 0, "clear above the grille");
        assert_eq!(
            alpha_at(11, 13),
            0,
            "the gap between grille and cradle stays open"
        );
        assert_eq!(alpha_at(11, 21), 0, "clear below the stem");
    }
}
