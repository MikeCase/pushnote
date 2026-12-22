# pushnote-tray

The tray app that sits beside the daemon: a StatusNotifierItem with the daemon's status and a
few actions, the Settings window for the whole config, and the recording pill that appears
while pushnote is listening. It is a second binary in the same crate as `pushnote-overlay`
(which stays the preview card the daemon spawns per note).

```
pushnote-tray        # tray icon + settings window (on demand) + recording pill (on demand)
```

## Requirements

- The pushnote daemon running and answering on its socket (the tray shows "Daemon not
  running" until it does, and picks it up by itself within a second of it starting).
- A StatusNotifierItem host (KDE Plasma's system tray). Without one the tray logs
  `tray unavailable` and the settings window and recording pill still work.
- Linux/X11 is the tested target (KDE Plasma 5.27). No config files of its own.

## How it runs

- **Socket:** `$PUSHNOTE_RUNTIME_DIR/pushnote.sock`, else `$XDG_RUNTIME_DIR/pushnote.sock`,
  else `/tmp/pushnote-<uid>/pushnote.sock` — the same lookup as the daemon's `paths.py`.
  Requests are the daemon's JSON-lines protocol: `status`, `config.get`, `config.set`,
  `retry`, one connection each, 2 s timeout.
- **Tray:** started automatically. It does not open a window until you ask for Settings.
- **Worker thread:** one background thread owns every socket call: a `status` poll every
  400 ms, plus jobs from the tray and the window (`config.get`, `config.set`, `retry`). The
  UI thread never waits on the daemon.
- **Exit:** "Quit tray" in the tray menu. Closing the Settings window only hides it. Stopping
  with SIGTERM is fine too (systemd). Run one tray per session: a second one adds a second
  tray icon.

### systemd user service (hint)

```ini
# ~/.config/systemd/user/pushnote-tray.service
[Unit]
Description=Pushnote tray (status, settings, recording pill)
PartOf=graphical-session.target
After=graphical-session.target
# only if the daemon is its own unit; the tray recovers on its own either way
Wants=pushnote.service

[Service]
ExecStart=%h/.local/bin/pushnote-tray
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
```

Put the release binary at `~/.local/bin/pushnote-tray` (`install -Dm755
target/release/pushnote-tray ~/.local/bin/pushnote-tray`), then
`systemctl --user daemon-reload && systemctl --user enable --now pushnote-tray`.

## Tray menu and icon

- Icon: freedesktop name `audio-input-microphone-symbolic` (drawn in the panel's own colour),
  switching to `media-record-symbolic` while recording. A hand-drawn 22 px + 44 px pixel
  microphone is supplied as the fallback (and is the macOS template image).
- Tooltip: `Pushnote — Idle`, `Pushnote — Recording…`, `Pushnote — Daemon not running`, with
  `· 2 notes queued · 1 failed` appended when the outbox is not empty.
- Menu (rebuilt whenever the status changes, and again when the menu is about to open):
  - `Pushnote — Idle` (status line, disabled), plus `2 notes queued · 1 failed` (disabled) when
    there is a queue
  - separator
  - `Settings…` — opens the Settings window (or brings it forward, keeping unsaved edits)
  - `Retry queued notes` — `{"cmd":"retry"}`; errors are logged to stderr
  - separator
  - `Quit tray`
- Left click on the icon is the same as `Settings…`.

Status lines: `Idle`, `Recording…`, `Transcribing…`, `Reviewing…`, `Saving…`,
`Daemon not running` (no socket, timeout, or a bad reply).

## Recording pill

A 332×44 capsule top-center of the primary display (its top edge 48 pt down, where the preview
card appears when recording stops): amber dot, **Recording**, the elapsed time in amber mono
(`0:07`), a hairline, and `[Meta+Alt+N] to stop`. It is a Rune overlay with
`OverlayInput::None`, `KeyPolicy::None` and no `request_keys()`: click-through, and it never
takes keyboard focus (verified live: X input focus is unchanged when it appears).

Shown by the worker when `status.state == "recording"`, hidden on any other state or when the
daemon stops answering. The clock starts when the tray first sees `recording` and ticks once
a second through `OverlayHandle::update`. Hide/show needs no different setup; it is prewarmed
and plays a small rise-and-fade on show.

## Settings window

820×720 regular window, titled `Pushnote Settings`, resizable down to 720×560 (each pane
scrolls). Dark warm-charcoal theme shared with the preview card (`src/theme.rs`).

- **Header:** tally dot, `Pushnote / SETTINGS`, and a status pill (`Daemon · Idle`,
  `Daemon · Recording…`, or `Daemon not running` in red).
- **Sidebar:** `Notes apps`, `Audio`, `Speech to text`, `Preview & outbox`; foot shows the
  daemon's version, the config path (`~/.config/pushnote/config.toml`) and
  `Ctrl+S saves · Esc closes`.
- **Footer:** status line (`Unsaved changes`, `Saving…`, `Saved`, an error, or
  `2 fields need a fix before saving.`) and `Reload`, `Close`, `Save`.
- **Notes apps:** default-app pills (`meta.sinks`); per-app card with an on/off switch, a
  `Default` badge on the current default, and fields — Notecraft (Notebook, Section,
  Notebooks folder, Page format: CMGFM / HTML / Notebook default), Anchor (Server URL,
  Token file, Tag, Request timeout), Markdown (Daily notes folder). Fields of a switched-off
  app are dimmed and read-only. The default app's switch is locked on; picking a switched-off
  app as default turns it on. At least one app is therefore always enabled, and the daemon's
  "default must be enabled" rule can't be broken from here.
- **Audio:** microphone pills from `meta.audio_sources` (plus the current id when it isn't
  listed) and a free-text device id field; speech threshold; silence hold (ms); max length
  (s); startup skip (s); keep recordings.
- **Speech to text:** model pills from `meta.stt_models` (plus current) with a free-text
  field; device pills (CUDA / CPU); precision pills from `meta.stt_compute_types`; language
  (code).
- **Preview & outbox:** preview mode pills (`overlay`, `auto`, `kdialog`, `none`); overlay
  program; auto-save after (s); outbox check every (s); retry delays (comma-separated
  seconds).
- **Save** (or `Ctrl+S`) validates every field locally with messages matching the daemon's
  rules (integers/floats and ranges, non-empty strings, `http(s)://` URL, language code,
  backoff list), then sends the **full config object**: it starts from the config the daemon
  returned and overwrites only the fields the form owns, so unknown sections, extra sink
  blocks and JSON types of untouched fields survive. On `ok` the form is rebuilt from the
  returned effective config and the footer says `Saved`; on `{"ok":false,"error":…}` or a
  socket error the message appears in the footer and in the banner, and edits are kept.
- **Reload** re-reads `config.get`, discarding edits. **Close** / `Esc` / `Ctrl+W` hides the
  window; the next open from the tray reloads from the daemon (if the window is already open,
  the tray click just brings it forward).
- **Before a config is loaded:** a centered card shows `Loading settings…`, or
  `Can't load settings` with the reason (e.g. `daemon not running (no socket at …)`) and a
  `Try again` button. A failed reload while a config is already shown keeps the draft and
  shows an error banner with its own `Try again`.

Rune has no dropdown or checkbox widgets in the core crate, so the panel is built from plain
elements: option pills (`role="radiogroup"` / `"radio"`, Tab-focusable, Enter/Space picks),
animating switches (`role="switch"`), single-line text fields, and pill buttons — all with
role/label/checked state for the accessibility tree.

## Dev and test hooks

- `PUSHNOTE_TRAY_OPEN=1` — open the Settings window at launch (also a quick way to reach it
  without a tray host).
- `PUSHNOTE_TRAY_FIXTURE=/path/to/fixture.json` — static mode for screenshots: no socket, no
  tray, no worker; the window opens at launch with canned data and the pill shows if the
  fixture says `recording`. `--scene NAME` applies a review state on top.

  ```json
  {"status": {"reachable": true, "state": "idle", "pending": 0, "failed": 0},
   "config_get": {"ok": true, "config": { … }, "meta": { … }},
   "pane": "apps"}
  ```

  Scenes: `apps`, `audio`, `stt`, `preview`, `dirty`, `saved`, `invalid`, `offline`,
  `error`, `loading`.

```sh
# snapshots (debug build: the tooling CLI is debug-only)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture.json ./target/debug/pushnote-tray \
    --window settings --scene audio --snap /tmp/settings-audio.png          # 1640x1440 (2x)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture-recording.json ./target/debug/pushnote-tray \
    --window pushnote-recording --snap /tmp/pill.png                        # 760x192 (2x)

cargo test    # config build/validate, draft cycling, status/menu text, tray icon, save flow
```

## Notes

- On X11 Rune logs `transparency unavailable for overlay pushnote-recording; drawing it
  opaque` at startup; the pill still renders as a rounded capsule with its shadow (verified in
  a live KWin session).
- The release binaries are large (~52 MB, symbol-stripped) because they statically link Rune
  (GPU stack, text stack, embedded font).
- After editing, the tray has no hot reload: restart the service.
