# pushnote-tray

The tray app that sits beside the daemon: a StatusNotifierItem with the daemon's status and a
few actions, the Settings window for the whole config, and the recording pill that appears
while pushnote is listening. It is a second binary in the same crate as `pushnote-overlay`
(which stays the preview card the daemon spawns per note).

```
pushnote-tray               # tray icon + settings window (on demand) + recording pill (on demand)
pushnote-tray --settings    # ask the running tray to open Settings (starts one if none is running)
```

## Requirements

- The pushnote daemon running and answering on its socket (the tray shows "Daemon not
  running" until it does, and picks it up by itself within a second of it starting).
- A StatusNotifierItem host (KDE Plasma's system tray). Without one the tray logs
  `tray unavailable` and the settings window and recording pill still work.
- Linux/X11 is the tested target (KDE Plasma 5.27). No config files of its own.

## How it runs

- **Socket to the daemon:** `$PUSHNOTE_RUNTIME_DIR/pushnote.sock`, else
  `$XDG_RUNTIME_DIR/pushnote.sock`, else `/tmp/pushnote-<uid>/pushnote.sock` — the same lookup
  as the daemon's `paths.py`. Requests are the daemon's JSON-lines protocol: `status`,
  `config.get`, `config.set`, `retry`, one connection each, 2 s timeout.
- **One tray per session:** it listens on `pushnote-tray.sock` in that same runtime directory.
  A second launch (from the desktop entry, or `pushnote-tray --settings`) sends `settings` to
  the running tray and exits 0; the running tray opens its Settings window (or brings it
  forward, keeping unsaved edits). `quit` is accepted on the same socket too. A stale socket
  left by a crash is replaced on the next start. Fixture runs (`PUSHNOTE_TRAY_FIXTURE`) never
  touch the session socket.
- **Tray:** started automatically. It does not open a window until you ask for Settings.
- **Window icon:** the pushnote mark is set with `rune::set_app_icon`, so the Settings window
  carries it in the title bar and window switcher (`_NET_WM_ICON` on X11).
- **Background thread:** one thread owns every daemon socket call: a `status` poll every
  400 ms, plus jobs from the tray and the window (`config.get`, `config.set`, `retry`). The
  UI thread never waits on the daemon.
- **Exit:** "Quit tray" in the tray menu. Closing the Settings window only hides it. Stopping
  with SIGTERM is fine too (systemd).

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

Put the release binary at `~/.local/bin/pushnote-tray`, then
`systemctl --user daemon-reload && systemctl --user enable --now pushnote-tray`.

## The mark and the tray icon

The pushnote mark is a rounded **note tile** in warm charcoal — one tighter corner like a page —
holding three amber **voice bars**. Recording swaps the bars for one lit **dot** (with a halo and
ring). It is the same mark everywhere: the app icon, the tray icon, and the preview card's tally
dot/amber palette.

The tray uses a dedicated tray-size variant, in `packaging/icons/tray/` (drawn from the same
24-unit geometry as the app icon):

- **Idle:** charcoal note tile inside a bright tungsten-amber frame, with amber bars (the middle
  bar brightest). On a dark panel the amber frame and bars carry the page-tile silhouette; on a
  light panel the charcoal tile does.
- **Recording:** the whole tile lights amber (charcoal frame) with one charcoal dot. Same
  silhouette, inverted fill — unmistakable beside idle at 22 px.

How it reaches the panel:

- **Themed SVGs:** `hicolor/scalable/apps/pushnote-tray.svg` and
  `hicolor/scalable/apps/pushnote-tray-recording.svg` (installed under
  `~/.local/share/icons/hicolor/scalable/apps/`). The tray sets its SNI `IconName` to
  `pushnote-tray` / `pushnote-tray-recording`. Neither name is `-symbolic`, so Plasma keeps their
  amber + charcoal colours instead of recolouring them to the panel text colour.
- **Embedded pixmaps:** the same artwork is embedded in the binary
  (`packaging/icons/tray/pushnote-tray-{idle,recording}-{22,44}.png`) and published as the SNI
  `IconPixmap` list (44 px + 22 px). Hosts that prefer pixmaps, or don't have the theme icons
  installed, draw the identical mark.
- The worker swaps both (`Tray::set_icon_name` + `Tray::set_icon`) when the status changes;
  the pixmaps ride along so either path shows the recording variant.
- Tooltip: `Pushnote — Idle`, `Pushnote — Recording…`, `Pushnote — Daemon not running`, with
  `· 2 notes queued · 1 failed` appended when the outbox is not empty.

### Menu

Rebuilt whenever the status changes, and again when the menu is about to open:

- `Pushnote — Idle` (status line, disabled), plus `2 notes queued · 1 failed` (disabled) when
  there is a queue
- separator
- `Settings…` — opens the Settings window (or brings it forward, keeping unsaved edits)
- `Retry queued notes` — `{"cmd":"retry"}`; errors are logged to stderr
- separator
- `Quit tray`

Left click on the icon is the same as `Settings…`.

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
a second through `OverlayHandle::update`. It is prewarmed and plays a small rise-and-fade on
show.

## Settings window

820×720 regular window, titled `Pushnote Settings`, resizable down to 720×560 (each pane
scrolls). Dark warm-charcoal theme shared with the preview card (`src/theme.rs`).

- **Header:** tally dot, `Pushnote / SETTINGS`, and a status pill (`Daemon · Idle`,
  `Daemon · Recording…`, or `Daemon not running` in red).
- **Sidebar:** `Notes apps`, `Audio`, `Speech to text`, `Preview & outbox`; foot shows the
  daemon's version, the config path (`~/.config/pushnote/config.toml`) and
  `Ctrl+S saves · Esc closes`.
- **Footer:** status line (`Unsaved changes`, `Saving…`, `Saved`, an error, or
  `One field needs a fix before saving.`) and `Reload`, `Close`, `Save`.

### Notes apps

Driven by the daemon's schema and the configured instances — nothing about the app types is
hard-coded:

- **One card per entry of `config.sinks`, in order.** Each card has:
  - an editable **name** (the instance's `label`), with the app type's label as a small tag
    (`NOTECRAFT`) and its `description` beside it, right under the name row;
  - a **Default** badge on the default app; every other card has a **Make default** button
    (making an app default turns it on);
  - the **enabled** switch (the default app's switch is locked on);
  - **Remove** — removing the default hands the default to the first enabled app left (or the
    first app at all, switched on);
  - the fields of its type, rendered from `meta.sink_types[type].fields`: `text` and `number`
    as single-line inputs, `bool` as a switch, `choice` as option pills (option values may be
    `""`). `hint` (when present) sits under the label; disabled apps dim and lock their
    fields; an app whose type the daemon no longer offers keeps its card, says so, and is
    saved back untouched.
- **+ Add notes app** (top right, always in view) opens the **type chooser**: a card over the
  window listing `meta.sink_types` with each type's label and description. Picking one adds an
  instance to the draft: id = the type id, or `type-2`, `type-3`, … when taken; name = the
  type's label; enabled; every field starts at the schema's `default`. If the list was empty the
  new app also becomes the default. Esc, **Cancel** or a click on the scrim closes the chooser.
  New apps are appended to the list; scroll the pane to reach them.
- **Save** validates: name non-empty; per type, required text fields non-empty, numbers are
  numbers, choices are one of their options; at least one app; a default that is on. Errors
  show inline (red border + message in the row's text column) and in the footer
  (`One field needs a fix before saving.`); nothing is sent while anything fails. A draft with
  no apps at all shows "No notes apps yet" and Save reports `Add at least one notes app.`
- **What is sent:** the full config object rebuilt from the loaded one — `audio`, `stt`,
  `preview`, `outbox` with your edits here, `sink` = default instance id, `sinks` = one object
  per instance with `type`, `label`, `enabled` and its field values. Unknown sections, unknown
  keys inside an existing app, and unknown app types survive untouched. `enabled_sinks` is
  never sent. (Configs from older daemons that still use `enabled_sinks` and type-less blocks
  load fine: the type defaults to the id and enablement is read from the old list; the next
  save writes the new shape.)

### Audio

Microphone pills from `meta.audio_sources` (plus the current id when it isn't listed) and a
free-text device id field; speech threshold; silence hold (ms); max length (s); startup skip
(s); keep recordings.

### Speech to text

Model pills from `meta.stt_models` (plus current) with a free-text field; device pills (CUDA /
CPU); precision pills from `meta.stt_compute_types`; language (code).

### Preview & outbox

Preview mode pills (`overlay`, `auto`, `kdialog`, `none`); overlay program; auto-save after
(s); outbox check every (s); retry delays (comma-separated seconds).

### Save / Reload / Close

**Save** (or `Ctrl+S`) sends the full config with `config.set`. On `ok` the form is rebuilt from
the returned effective config and the footer says `Saved`; on `{"ok":false,"error":…}` or a
socket error the message appears in the footer and in a banner, and edits are kept. **Reload**
re-reads `config.get`, discarding edits. **Close** / `Esc` / `Ctrl+W` hides the window; the next
open from the tray reloads from the daemon (if the window is already open, the tray click just
brings it forward). Before a config is loaded a centered card shows `Loading settings…`, or
`Can't load settings` with the reason and a `Try again` button.

Rune has no dropdown or checkbox widgets in the core crate, so the panel is built from plain
elements: option pills (`role="radiogroup"` / `"radio"`, Tab-focusable, Enter/Space picks),
animating switches (`role="switch"`), single-line text fields, and pill buttons — all with
role/label/checked state for the accessibility tree.

## Install hints

```sh
# binary
install -Dm755 target/release/pushnote-tray ~/.local/bin/pushnote-tray
# icons (hicolor layout): app icon + the full-colour tray icons + PNG renders
cp -r packaging/icons/hicolor ~/.local/share/icons/
gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor  # or kbuildsycoca5
# desktop entry (launcher → Settings; starts the tray if needed, otherwise hands over)
install -Dm644 packaging/pushnote.desktop ~/.local/share/applications/pushnote.desktop
```

## Dev and test hooks

- `PUSHNOTE_TRAY_OPEN=1` — open the Settings window at launch (same as `--settings` for a first
  instance).
- `PUSHNOTE_TRAY_FIXTURE=/path/to/fixture.json` — static mode for screenshots: no socket, no
  tray, no control socket, no worker; the window opens at launch with canned data and the pill
  shows if the fixture says `recording`. `--scene NAME` applies a review state on top.

  ```json
  {"status": {"reachable": true, "state": "idle", "pending": 0, "failed": 0},
   "config_get": {"ok": true, "config": { … }, "meta": { … }},
   "pane": "apps"}
  ```

  The fixture's `config` is the new shape (instances under `sinks` with `type`/`label`/`enabled`)
  and its `meta` carries `sink_types`. Scenes: `apps`, `five` (Command + Webhook filled),
  `plugin` (a `myapp` plugin type), `add` (chooser open), `missing` (required URL error),
  `default-anchor`, `removed` (default handover), `empty` (no apps), `audio`, `stt`,
  `preview`, `dirty`, `saved`, `invalid`, `offline`, `error`, `loading`. The `five`, `plugin`
  and `missing` scenes move the new cards to the top so one snapshot shows them.

```sh
# snapshots (debug build: the tooling CLI is debug-only)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture.json ./target/debug/pushnote-tray \
    --window settings --scene five --snap /tmp/settings-five.png        # 1640x1440 (2x)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture-recording.json ./target/debug/pushnote-tray \
    --window pushnote-recording --snap /tmp/pill.png                    # 760x192 (2x)

cargo test    # config build/validate, app add/remove/default rules, schema parsing, save flow, icons
python3 packaging/icons/generate.py   # redraw every icon and preview
```

## Notes

- On X11 Rune logs `transparency unavailable for overlay pushnote-recording; drawing it
  opaque` at startup; the pill still renders as a rounded capsule with its shadow (verified in
  a live KWin session).
- The release binaries are large (~52 MB, symbol-stripped) because they statically link Rune
  (GPU stack, text stack, embedded font).
- After editing, the tray has no hot reload: restart the service.
