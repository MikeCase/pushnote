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
- Linux/X11 (KDE Plasma 5.27) or Windows 11. On Linux a StatusNotifierItem host is needed
  (KDE Plasma's system tray); without one the tray logs `tray unavailable` and the settings
  window and recording pill still work. On Windows the tray is a notification-area icon
  (Windows 10/11 may tuck it into the overflow chevron by default).
- No config files of its own.

## How it runs

- **Socket to the daemon:** on Linux `$PUSHNOTE_RUNTIME_DIR/pushnote.sock`, else
  `$XDG_RUNTIME_DIR/pushnote.sock`, else `/tmp/pushnote-<uid>/pushnote.sock` — the same lookup
  as the daemon's `paths.py`. On Windows the daemon listens on TCP loopback
  `127.0.0.1:3946` (`$PUSHNOTE_IPC_PORT` overrides the port). Requests are the daemon's
  JSON-lines protocol on both: `status`, `config.get`, `config.set`, `retry`, `stt.models`,
  `stt.download`, `update.check`, `update.install`, `toggle`, one connection each. Most
  requests time out after 2 s; `update.check` (30 s) and `update.install` (300 s) wait longer
  because the daemon answers them only after talking to GitHub.
- **One tray per session:** on Linux it listens on `pushnote-tray.sock` in that same runtime
  directory; on Windows it listens on TCP loopback `127.0.0.1:3945`
  (`$PUSHNOTE_CONTROL_PORT` overrides the port) and answers a second launch with `ok` before
  acting. A second launch (from the desktop entry, or `pushnote-tray --settings`) sends
  `settings` to the running tray and exits 0; the running tray opens its Settings window (or
  brings it forward, keeping unsaved edits). `quit` is accepted on the same channel too. On
  Linux a stale socket left by a crash is replaced on the next start; Windows frees the port
  with the process. Fixture runs (`PUSHNOTE_TRAY_FIXTURE`) never touch the control channel.
- **Tray:** started automatically. It does not open a window until you ask for Settings.
- **Window icon:** the pushnote mark is set with `rune::set_app_icon`, so the Settings window
  carries it in the title bar and window switcher (`_NET_WM_ICON` on X11; `WM_SETICON` on
  Windows).
- **Background thread:** one thread owns every daemon call: a `status` poll every
  400 ms, plus jobs from the tray, the window and the hotkey listener (`config.get`,
  `config.set`, `retry`, `stt.models`, `stt.download`, `update.check`, `update.install`,
  `toggle`). While a model download is running it also refreshes `stt.models` every 800 ms.
  The UI thread never waits on the daemon.
- **Global hotkey:** the tray owns a real native shortcut (`hotkey.rs`): `XGrabKey` on
  Linux/X11 (`x11rb`, pure Rust) and `RegisterHotKey`/`UnregisterHotKey` on Windows
  (`windows-sys`). The accelerator is `config.hotkey.toggle`
  (default `Meta+Alt+N`; empty disables it). The grammar: `+`-separated modifiers Ctrl/Control,
  Alt, Shift, Meta/Super/Win followed by one key token — a single printable character, Space,
  Enter/Return, Tab, Esc/Escape, Backspace, Delete, Insert, Home, End, PageUp, PageDown, Up, Down,
  Left, Right, or F1–F24; at least one modifier; duplicates collapse; display is normalised to
  Ctrl/Alt/Shift/Meta (and `Escape`). On X11 the grab covers Caps Lock / Num Lock variants
  (`mask | LockMask | Mod2Mask`), ignores auto-repeat (one press per physical hold), and sends
  `{"cmd":"toggle"}` on its own jobs channel so the X event loop never waits on a socket. On
  Windows the listener runs on its own thread with a message queue, registers with
  `MOD_NOREPEAT` so holding the chord still sends exactly one toggle, maps keys to virtual-key
  codes on the US layout (other characters go through `VkKeyScanW`), and polls the queue every
  10 ms for commands and `WM_HOTKEY`. It is
  read from `config.get` at launch (and again when the daemon comes back or any config loads) and
  re-grabbed immediately when Settings saves. A failed grab (the combination is already taken —
  `BadAccess` on X11, `ERROR_HOTKEY_ALREADY_REGISTERED` on Windows — or on X11 there is no display
  / no key for it, or on Windows no key for it) is logged to stderr
  (`pushnote-tray: hotkey unavailable: Ctrl+Alt+N is already taken by another app`) and shown in
  the tray tooltip and menu (`· hotkey unavailable`, plus a `Hotkey: …` line with the reason),
  and in Settings → Hotkey (Tray status). A throwaway second instance grabbing the same combo
  fails too; two instances never share the shortcut.
- **Exit:** "Quit tray" in the tray menu (or `quit` on the control channel), which releases the
  shortcut (ungrabs the key on X11 / unregisters the hotkey on Windows) before the process ends.
  Closing the Settings window only hides it. Stopping with SIGTERM is fine too (systemd).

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
  there is a queue. When the hotkey grab failed the status line ends in `· hotkey unavailable`
  and a second disabled line reads `Hotkey: <reason>` (for example
  `Hotkey: Ctrl+Alt+N is already taken by another app`)
- separator
- `Update available: v0.2.3…` — only when the daemon's last GitHub-release check
  (`status.update`) found a newer version; opens Settings on the Updates pane (or brings
  Settings forward there, keeping unsaved edits)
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
- **Sidebar:** `Notes apps`, `Hotkey`, `Audio`, `Speech to text`, `Preview & outbox`,
  `Updates`; foot shows the daemon's version, the config path (`~/.config/pushnote/config.toml`)
  and `Ctrl+S saves · Esc closes`.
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

### Hotkey

- **Current shortcut** as keycaps (`Ctrl` `Alt` `N`), or a `Disabled` pill when
  `hotkey.toggle` is empty. An unparseable value shows in the error colour.
- **Record shortcut** starts capture: `Press keys… [Esc] to cancel` replaces the buttons'
  label with **Cancel recording**. While capturing, the window's key handler consumes every key:
  Esc cancels the capture (not the window); a chord with at least one modifier is canonicalised
  (`Ctrl+Alt+N`, `Shift+F9`, `Ctrl+Shift+Space`, …) into the shortcut; a bare key leaves the
  hint `Include Ctrl, Alt, Shift or Meta.` and keeps capturing; repeats are ignored. `Ctrl+S`
  during capture is recorded as a shortcut, not a save. Switching panes, saving, reloading or
  closing the window cancels capture.
- **Clear** disables the shortcut (empty string). **Save** sends `{"hotkey":{"toggle":…}}` in
  the full config (other keys under `hotkey` survive) and the tray re-grabs it at once.
- **Tray status** (when reported by the listener): `Grabbing <accel>` (amber dot),
  `No shortcut grabbed`, or `Unavailable — <reason>` in red (`BadAccess` on X11 /
  `ERROR_HOTKEY_ALREADY_REGISTERED` on Windows: another app owns the combination; on X11 a
  missing display; either platform: no key for it on this keyboard).
- Hint: "Global shortcut for start, stop and cancel. Applied by the tray icon when you save; if
  another app already owns the combination, the tray shows it as unavailable." The default is
  `Meta+Alt+N`; `Ctrl+Alt+N` is noted as a common alternative.
- Validation matches the daemon's `parse_accelerator`: an empty value disables, anything else
  must parse; failures show `Use a shortcut like Ctrl+Alt+N, or clear it to disable.` inline and
  block the save.
- The recording pill's `… to stop` hint follows the configured shortcut: the keycap shows it
  when it fits (up to 16 characters, e.g. `Ctrl+Alt+N`), longer chords show
  `press the shortcut to stop`, and a disabled shortcut shows just `to stop`.

### Audio

Microphone pills from `meta.audio_sources` (plus the current id when it isn't listed) and a
free-text device id field.

Capture card:

- **Speech threshold** is a slider: 0–2000 in steps of 10 (default 350, a raw int16 RMS level for
  a 100 ms block). The track is amber up to a round knob; click anywhere on it or drag, or use
  Left/Right, Up/Down (one step), Page Up/Page Down (ten steps), Home/End (0 / 2000) while
  focused. Next to it, a 64 pt mono field holds the exact value and a readout shows the level in
  dBFS computed as `20*log10(v/32768)`: `350` shows `≈ −39 dBFS`, `0` shows `−∞ dBFS`, a
  non-numeric field shows `—`. Both controls edit the same draft integer; the payload sends the
  integer. Save rejects anything outside 0–2000 (`Enter a whole number from 0 to 2000.`).
- **Silence hold** (ms), **Max length** (s), **Startup skip** (s) — numeric fields with unit
  suffixes.
- **Keep recordings** switch, then **Recordings folder** (`audio.keep_dir`, default
  `~/.local/share/pushnote/audio`): a mono field, dimmed and locked while Keep recordings is
  off. Under it the `~` path is expanded to its absolute form (`→ /home/…`). The hint: kept
  recordings move here as `YYYY-MM-DD_HHMMSS_<id>.wav`; it is a folder on disk, not the runtime
  temp dir. Save requires a non-empty folder (`Recordings folder is required.`); an older config
  without `keep_dir` loads with the default folder and is saved with it.

### Speech to text

Model pills from `meta.stt_models` (plus current) with a free-text field; device pills (CUDA /
CPU); precision pills from `meta.stt_compute_types`; language (code).

The model block also shows the daemon's cache state from `stt.models` (fetched when Settings
opens, when the pane is shown, after a save, and polled every 800 ms while a download runs):

- Pills for cached models carry a small amber dot (accessible label `… (downloaded)`).
- Under the field, a status box for the selected model (pills or a typed custom id):
  - `● Downloaded` when it is cached (or the latest job finished it);
  - `Not downloaded` with an amber **Download** button; clicking sends
    `{"cmd":"stt.download","model":…}` for the selected id (custom ids included) and the button
    stays in place, disabled, until the job ends;
  - `Downloading <model>…` with three pulsing amber dots while that model downloads; a download
    for another model shows as an extra `Downloading <other>…` line, and the Download button for
    the selected model stays disabled meanwhile;
  - a failed job shows `Download failed: <msg>` (or `Download of <other> failed: …`) in red and
    re-enables Download; a refused request (`{"ok":false,"error":…}`, e.g. `a download is already
    running (medium)`) or a failed `stt.models` check (`Couldn't check models: …`) appears in red
    too;
  - `Models are cached in <download_dir>` in small mono text (truncated in the middle).
- The model description mentions downloading to skip the load wait on the first note.

### Preview & outbox

Preview mode pills (`overlay`, `auto`, `kdialog`, `none`); overlay program; auto-save after
(s); outbox check every (s); retry delays (comma-separated seconds).

### Updates

Check GitHub Releases for a newer Pushnote and hand the install to the daemon.

- **Release card:**
  - **Current version** — `vX.Y.Z` in a monospace pill, from `meta.version` (falling back to the
    last check's `current`, then `unknown`).
  - **Latest release** — the daemon's last check, from `update.check` or the `update` object in
    `status`: `Not checked yet`, `Checking…` (with the pulsing dots; **Check for updates** stays
    in place disabled while a request is in flight, and while an install is), `You're up to date
    (vX)` (amber dot), `Update available: vX.Y.Z` (amber dot, with `You're on vX`), or
    `Couldn't check for updates` (red dot + the daemon's error message).
  - **Check for updates** sends `{"cmd":"update.check"}` on the worker thread; the reply's
    top-level fields (`ok`, `current`, `latest`, `has_update`, `release_url`, `checked_at`)
    update the pane. A failed reply shows its `error` inline.
- **Install card** (only while `has_update` is true): the **Install update** button (Windows) /
  **Download update** (Linux), a **Release page** button that opens `release_url` through
  Rune's URL opener (an open failure is shown inline), and the URL in small monospace. Clicking
  the install button sends `{"cmd":"update.install"}`:
  - while the request is in flight and on Windows: `Downloading and starting the installer…
    Pushnote will restart.` (Linux: `Downloading the update package…`) with the pulsing dots;
  - Windows reply (`{"ok":true,"installing":true,"version":…}`): `Starting the installer for
    vX — Pushnote will restart.` and the button stays off for that release;
  - Linux reply (`{"ok":true,"downloaded":true,"path":…,"command":…,"version":…}`): a status
    box with `Downloaded vX.`, the saved path, and the install command in a code row with a
    **Copy** button (`tx.copy`; the label flips to `Copied`) — run it in a terminal;
  - `{"ok":false,"error":…}`: `Couldn't install the update: …` / `Couldn't download the update:
    …` in red; the button re-enables for a retry.
  - A new check for the same release keeps the install output; a different release (or up to
    date) clears it and re-enables the button.
- **Auto-check for updates** switch bound to `updates.auto_check` (draft field, default on;
  old configs without `[updates]` load as on). Hint: "Checks GitHub Releases on startup and
  daily. No account or telemetry." Like every other field it is saved by **Save** / `Ctrl+S`
  (`updates: {auto_check: …}` in the full config, unknown keys under `updates` preserved) and
  reset by **Reload**.
- The daemon's `status` reply carries its last check as `update` — `{"ok":true,"current":
  "0.2.2","latest":"v0.2.3","has_update":true,"release_url":…,"checked_at":…}` or `{"ok":false,
  "error":…}`, absent/null in older daemons. The tray parses it leniently; an unchanged status
  object never overwrites a fresh manual check, while a changed one updates both the tray menu
  and the pane. A running status poll does not clobber an in-flight manual check.

### Save / Reload / Close

**Save** (or `Ctrl+S`) sends the full config with `config.set` (including `audio.keep_dir`,
`hotkey.toggle` and `updates.auto_check`). On `ok` the form is rebuilt from the returned effective config and the footer
says `Saved`; on `{"ok":false,"error":…}` or a daemon error the message appears in the footer
and in a banner, and edits are kept. Saving also hands the new global hotkey to the shortcut
listener. **Reload** re-reads `config.get`, discarding edits (and re-syncs the hotkey grab).
**Close** / `Esc` / `Ctrl+W` hides the window; the next open from the tray reloads from the
daemon (if the window is already open, the tray click just brings it forward). While the
Hotkey pane is capturing a shortcut, Esc cancels the capture instead of closing. Before a config
is loaded a centered card shows `Loading settings…`, or `Can't load settings` with the reason
and a `Try again` button.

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
   "stt_models": {"ok": true, "models": [ … ], "job": null, "download_dir": "…"},
   "pane": "apps"}
  ```

  The fixture's `config` is the new shape (instances under `sinks` with `type`/`label`/`enabled`,
  `audio.keep_dir`, `hotkey.toggle`, `updates.auto_check`) and its `meta` carries `sink_types`.
  `status.update` (same shape as the daemon's `status` reply) sets the update state the tray
  menu and Updates pane start with. `stt_models` is an `stt.models` reply applied at startup
  (cached flags, latest job, cache folder). Scenes:
  `apps`, `five` (Command + Webhook filled), `plugin` (a `myapp` plugin type), `add` (chooser
  open), `missing` (required URL error), `default-anchor`, `removed` (default handover),
  `empty` (no apps), `audio`, `audio-keep` (keeping recordings), `audio-high` (threshold 1200),
  `audio-quiet` (80), `stt`, `stt-missing` (`medium` selected, not cached), `stt-downloading`
  (job for `medium`), `stt-other` (download running for `medium` while cached
  `large-v3-turbo` is selected), `stt-done`, `stt-error` (failed job), `stt-custom` (typed
  model id), `hotkey` (`Ctrl+Alt+N`), `hotkey-default`, `hotkey-capturing`,
  `hotkey-capturing-hint` (bare-key hint), `hotkey-disabled`, `hotkey-invalid`,
  `hotkey-unavailable` (grab conflict), `preview`, `updates` (never checked),
  `updates-current` (up to date), `updates-available` (v0.2.3 ready to install),
  `updates-checking`, `updates-error`, `updates-installing`, `updates-started` (installer
  started), `updates-downloaded` (Linux package + command), `updates-install-error`, `dirty`,
  `saved`, `invalid`, `offline`, `error`, `loading`. `pane` in the fixture can be `apps`,
  `hotkey`, `audio`, `stt`, `preview` or `updates`. The `five`, `plugin` and `missing` scenes
  move the new cards to the top so one snapshot shows them. `--size 820x1060` gives a taller
  snapshot that also shows the lower Audio rows and the full Updates pane.

```sh
# snapshots (debug build: the tooling CLI is debug-only)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture.json ./target/debug/pushnote-tray \
    --window settings --scene five --snap /tmp/settings-five.png        # 1640x1440 (2x)
PUSHNOTE_TRAY_FIXTURE=/tmp/fixture-recording.json ./target/debug/pushnote-tray \
    --window pushnote-recording --snap /tmp/pill.png                    # 760x192 (2x)

cargo test    # config build/validate, app add/remove/default rules, schema parsing, save flow,
              # hotkey grammar/key mapping/debounce, STT model status, update check/install
              # parsing and state, tray update menu item, slider mapping/dBFS, icons
python3 packaging/icons/generate.py   # redraw every icon and preview
```

## Notes

- On Linux the tray calls `rune::set_app_id("pushnote")` before `run`, so the Settings window reports X11 `WM_CLASS` / Wayland `app_id` `pushnote` (matching the `.desktop` entry's `StartupWMClass` and Pushnote's context capture); the overlay uses `pushnote-overlay`.
- On X11 Rune logs `transparency unavailable for overlay pushnote-recording; drawing it
  opaque` at startup; the pill still renders as a rounded capsule with its shadow (verified in
  a live KWin session). On Windows 11 the pill renders with real transparency and click-through
  (verified in a live RDP session).
- The release binaries are large (~52 MB on Linux, symbol-stripped) because they statically link
  Rune (GPU stack, text stack, embedded font).
- After editing, the tray has no hot reload: restart the service.
- On Windows the text falls back from Fira Sans / IBM Plex Mono to Segoe UI / Consolas (or
  Cascadia Mono when installed); `AppSpec::families` carries the full fallback lists.
- On Windows, selected-text capture in the daemon briefly copies with Ctrl+C and restores the
  previous text clipboard; it skips when the foreground window belongs to Pushnote
  (Settings/overlay/tray), waits for the hotkey modifiers to release before copying, and can't
  restore non-text clipboard formats (see Windows notes in README).
- On Windows the Settings window can open behind the foreground app when the tray was started
  by Task Scheduler or another non-foreground launcher, because Windows' foreground lock
  restricts `SetForegroundWindow`; opening it from the tray menu or a foreground terminal brings
  it up as usual.
- On Windows the tray calls `AllowSetForegroundWindow(ASFW_ANY)` from its `WM_HOTKEY` handler
  before toggling: that handler holds foreground activation permission, and the
  daemon-spawned preview overlay otherwise cannot take the foreground through Rune's
  `request_keys`. Windows revokes the grant on the next user input, so a keystroke or click
  elsewhere between the hotkey press and the overlay showing (for example during a manual stop)
  can leave the card without keyboard focus. The overlay has its own Win32 fallback for that
  case: it retries forcing itself to the foreground every 70 ms
  (`AllowSetForegroundWindow` + `SetForegroundWindow`, then `AttachThreadInput` to the
  foreground thread + `BringWindowToTop`/`SetForegroundWindow`/`SetFocus`) and stops as soon
  as it owns the foreground or after about 0.8 s, so it stops retrying rather than fight a
  click elsewhere. Setting `PUSHNOTE_FOCUS_LOG=<path>` appends one line per attempt.
- The global shortcut is grabbed with X11 `XGrabKey` on Linux (needs an X11 display; on Wayland
  without Xwayland it logs `hotkey unavailable: no X11 display` and the tray keeps working) and
  with `RegisterHotKey` on Windows. A combination another client already owns — KDE's custom
  shortcuts included — fails with `BadAccess` (Linux) or error 1409 (Windows); the dark-red
  `Unavailable — <combo> is already taken by another app` status and the tray's `Hotkey: …` menu
  line name the conflict. Remove the old shortcut (or pick another one in Settings → Hotkey) and
  Save.

## Windows build and snapshots

Build from `overlay/` with `cargo build --release` (or `cargo build` for the debug tooling). The
pinned 1.99.1 toolchain works with either `x86_64-pc-windows-msvc` or
`x86_64-pc-windows-gnu`; binaries land at `target\release\pushnote-tray.exe` and
`target\release\pushnote-overlay.exe`. `x11rb` is only pulled on unix targets and `windows-sys`
only on Windows.

```powershell
# snapshots (debug build), same fixture JSON and --scene names as Linux
$env:PUSHNOTE_TRAY_FIXTURE = 'C:\path\to\fixture.json'
.\target\debug\pushnote-tray.exe --window settings --scene apps --snap C:\path\settings-apps.png
$env:PUSHNOTE_TRAY_FIXTURE = 'C:\path\to\fixture-recording.json'
.\target\debug\pushnote-tray.exe --window pushnote-recording --snap C:\path\pill.png
.\target\debug\pushnote-overlay.exe --window pushnote-overlay --snap C:\path\overlay.png
```
