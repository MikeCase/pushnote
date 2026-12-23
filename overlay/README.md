# pushnote-overlay

The preview card pushnote's daemon spawns once per voice note. A frameless, always-on-top
Rune overlay near the top-center of the primary display: you check the transcript, fix it if
needed, pick where it goes, and tell the daemon what to do. It is a dumb view — it holds no
state of its own.

The same crate builds **`pushnote-tray`** (`src/bin/pushnote-tray/`), the long-running tray app:
status icon and menu, the Settings window for the whole config, and the recording pill. See
[TRAY.md](TRAY.md). Both binaries share the palette and type in `src/theme.rs`; the pushnote
mark (app icon, tray icon, its themed SVGs) and the desktop entry live in `packaging/`.

```sh
cargo build --release   # -> target/release/pushnote-overlay and target/release/pushnote-tray
cargo test              # preview-card protocol + tray config/draft/status tests
```

## Protocol

**stdin** — one JSON object, read to EOF (close stdin after writing it):

```json
{
  "text": "Check the reconnect backoff in the proxy client.",
  "chips": ["repo `pushnote`", "branch `main`", "app `Code`"],
  "destinations": [
    {"id": "notecraft", "label": "Notecraft"},
    {"id": "anchor", "label": "Anchor"},
    {"id": "markdown", "label": "Markdown"}
  ],
  "destination": "notecraft",
  "timeout_s": 30
}
```

- `text` — the transcript. Preselected on open, so typing replaces it.
- `chips` — context pills; may be empty or missing. `key \`value\`` and `key value` both render
  as a key + value pill; anything else shows as plain text.
- `destinations` — the places this note can go. Each entry is `{"id": "...", "label": "..."}`;
  `label` is what the pill shows (defaults to `id` when missing or blank), `id` is what comes
  back on stdout. Unknown keys in an entry are ignored. Entries need a non-empty string `id`.
  - Two or more entries: the header shows the current destination as a pill; clicking it or
    pressing `Ctrl+D` cycles to the next one, wrapping around. The footer gains a
    `Ctrl D destination` hint.
  - Exactly one entry: shown as plain text, no cycling, no hint; its `id` still comes back.
  - Empty array, or no `destinations` key at all: the picker is hidden (see below).
- `destination` — with `destinations`, the `id` to start on (unknown or missing → the first
  entry). Without `destinations`, the old single-label behaviour: the string is shown as
  `→ Notecraft`, empty or missing hides it, and nothing is reported back.
- `timeout_s` — idle seconds before the card saves by itself. Missing → 30. `0` or negative
  disables the auto-save. The countdown restarts on every key, edit, or click inside the card.
- Unknown top-level keys are ignored. Wrong types or malformed JSON → exit 2 with a message on
  stderr.

**stdout** — exactly one JSON line, then the card hides and the process exits 0:

```json
{"action":"save","destination":"notecraft","text":"<final edited text>"}
{"action":"discard","destination":"notecraft"}
{"action":"rerecord","destination":"notecraft"}
```

- `destination` is the selected destination `id`, on every action (`save`, `discard` and
  `rerecord`), so the daemon knows where the note was headed when the user chose. It is
  **omitted** when the payload named no destinations (no `destinations`, or an empty array).
- `text` is present on `save` only.

Nothing else is ever written to stdout. Rune's own diagnostics go to stderr.

## Interaction

| Input | Result |
|---|---|
| `Enter` | `save` with the edited text; an empty or blank field is `discard` |
| `Esc` | `discard` |
| `Ctrl+R` | `rerecord` |
| `Ctrl+D` | next destination (wraps around; only when there are two or more) |
| clicking the destination pill | same as `Ctrl+D` |
| `Shift+Enter` | newline in the transcript (Enter still saves) |
| **Discard** / **Save** buttons | same as `Esc` / `Enter` |
| clicks on the card's blank areas or the destination pill | keep the transcript focused |

The transcript wraps over three lines and scrolls beyond that, keeping the caret in view.
Chips wrap onto a second row; longer ones are elided rather than overflowing. A destination
label longer than about 190 pt is elided inside the pill. A 30 s idle auto-save works like
`Enter` (current text, or `discard` when empty) and carries the current destination.

## Build

```sh
cargo build          # -> target/debug/pushnote-overlay
cargo build --release   # -> target/release/pushnote-overlay (pushnote-overlay.exe on Windows)
```

`rust-toolchain.toml` pins Rust 1.99.1, the channel Rune itself develops on. Cargo 1.97.1
(this machine's previous default) refuses to load Rune's manifests as a git dependency
("`default-features = false` cannot override workspace's `default-features`"), so build with
the pinned toolchain — plain `cargo build` in this folder picks it up.

Windows builds work with the same pinned toolchain on either `x86_64-pc-windows-msvc` or
`x86_64-pc-windows-gnu` (`cargo build --release` in `overlay\` from PowerShell or cmd). The
only platform-specific dependencies are `x11rb` (unix) and `windows-sys` (Windows), both behind
target cfg. Text falls back from Fira Sans / IBM Plex Mono to Segoe UI / Consolas (Cascadia
Mono when installed) via `AppSpec::families`.

On Windows `overlay/build.rs` embeds `packaging/windows/pushnote.ico` into both executables
with `winresource` (resource ID 1, the same multi-size icon Inno Setup uses), so
`pushnote-tray.exe` carries the app icon in Explorer, the taskbar and the Start Menu
shortcuts. The tray calls `rune::set_app_icon_resource(1)` on Windows to use that resource for
its windows; Linux builds skip the resource step and keep `rune::set_app_icon(APP_ICON_PNG)`.
`build.rs` warns and skips if the icon file is missing.

The Rune git rev is pinned in `Cargo.toml` and in `Cargo.lock`. A warm dependency cache
lives in `/tmp/rune-target`; `CARGO_TARGET_DIR=/tmp/rune-target cargo build` reuses it.

## Headless checks

Debug builds include Rune's tooling CLI. The overlay is the `pushnote-overlay` window:

```sh
# render the card without a display server (PNG is 2x: 1384x644 for the 692x322 window)
./target/debug/pushnote-overlay --window pushnote-overlay --snap /tmp/overlay.png < sample.json

# drive keys and read the answer on stdout
printf '[{"t":0.1,"type":"key","name":"Enter"}]' > enter.json
./target/debug/pushnote-overlay --window pushnote-overlay --script enter.json < sample.json
# {"action":"save","destination":"notecraft","text":"..."}

printf '[{"t":0.1,"type":"key","name":"r","cmd":true}]'  # Ctrl+R -> rerecord
printf '[{"t":0.1,"type":"key","name":"Escape"}]'        # Esc    -> discard
printf '[{"t":0.1,"type":"key","name":"d","cmd":true}]'  # Ctrl+D -> next destination
printf '[{"t":0.1,"type":"type","text":"replaced"},{"t":0.4,"type":"key","name":"Enter"}]'
printf '[{"t":0.1,"type":"tap","key":"save"}]'           # click Save / "discard" / "destination"
```

With a terminal on stdin, or with no piped payload and a tooling flag, a built-in demo note
(three destinations) is shown so `--snap` works with nothing attached. A piped but empty stdin
without flags is an error (exit 2).

The headless runner fast-forwards idle gaps without polling, so the idle auto-save only shows
up there with a short `timeout_s` (around 0.1 s). In the real window it fires on time.

## Notes for the daemon

- Write the JSON, close stdin, and read stdout until the process exits — one line is the
  whole answer. The overlay exits on its own, including at the idle timeout, so a daemon-side
  kill timer is only a backstop.
- Read `destination` from any action's answer (absent when `destinations` was empty or not
  sent) and route the note by that id; labels are display-only and may contain spaces,
  punctuation or non-ASCII.
- The picked destination is reported even on `discard` and `rerecord`: it is where the note
  was headed when the user acted on the preview, not a promise it was written there.
- Do not pass arguments; arguments mean "tooling CLI".
- The overlay takes X keyboard focus when it shows and does not restore the previous window
  afterwards — that stays the daemon's job.
- On Windows the overlay renders with rounded corners, drop shadow and transparent margins in a
  live session (verified on Windows 11), and the transparent margin is click-through. Rune's
  `KeyPolicy::OnDemand` takes the foreground only when Windows' foreground lock allows the
  process (the process recently had user input or was granted the right by
  `AllowSetForegroundWindow`); a click on the card always focuses it, and showing alone never
  steals focus when Windows refuses. The tray grants foreground permission (`ASFW_ANY`) from
  its `WM_HOTKEY` handler on every hotkey press, so the daemon-spawned overlay normally takes
  focus via Rune's `request_keys`. Windows revokes that grant on the next user input, so a
  keystroke or click elsewhere between the hotkey press and the overlay showing (for example
  during a manual stop) can leave the card without keyboard focus. The overlay also runs its
  own Win32 fallback (`win_focus` in `src/main.rs`): each frame it finds its own visible
  top-level window and tries `AllowSetForegroundWindow` + `SetForegroundWindow`, then, if
  refused, attaches to the current foreground thread (`AttachThreadInput`) and calls
  `BringWindowToTop` + `SetForegroundWindow` + `SetFocus`. It retries every 70 ms and stops as
  soon as the card owns the foreground, or after about 0.8 s (12 attempts) so it never fights a
  click elsewhere once the card is up. `PUSHNOTE_FOCUS_LOG=<path>` appends one line per attempt
  (hwnd, foreground before/after, whether attaching succeeded) for diagnosis; the headless
  tooling CLI skips the fallback.
- On X11 Rune may log `transparency unavailable ... drawing it opaque` to stderr on startup;
  on the target desktop (KWin, compositing on) the card still renders with rounded corners and
  a drop shadow, as verified in a live session.
- `pushnote-overlay` is built for the Rune rev in `Cargo.toml`; bump the rev deliberately and
  re-run the headless checks above.
