# Pushnote

A push-to-talk scratchpad for the desktop. Press a hotkey anywhere, say the
thought, check the transcript in a small overlay card, hit Enter — and it lands
as a dated bullet in your notes app, tagged with the repo, branch, file and
window you were looking at.

Everything runs locally. Audio never leaves the machine; the only network hop
is to a self-hosted [Anchor](#anchor) instance if you enable that sink.

The full design notes live in [DESIGN.md](DESIGN.md).

## How it works

1. **Press `Meta+Alt+N`** (or whatever shortcut you bind to `pushnote toggle`).
   A recording pill appears in the corner and a snapshot of the active window,
   repo, branch and file is taken.
2. **Speak.** Recording auto-stops after 1.5 s of silence, or press the hotkey
   again. A hard cap (5 min) guards against a forgotten mic.
3. **Local transcription** with `faster-whisper` (`large-v3-turbo` on CUDA,
   with a CPU fallback), biased with the repo/branch/filename and any
   `.pushnote.toml` glossary terms.
4. **Preview card** (a small Rune overlay, top-centre): editable transcript
   pre-selected, context chips, and `→ Notecraft ⌄`. **Enter** saves, **Esc**
   discards, **Ctrl+R** re-records, **Ctrl+D** or clicking the pill cycles the
   destination for this note, **Shift+Enter** adds a newline. 30 s of idle
   auto-saves the text as-is.
5. **Delivery** goes through a SQLite outbox with retry/backoff, so a notes app
   being down or a network blip doesn't lose the note.

A tray icon shows the daemon state, opens the **Settings** window (full
configuration, including which notes apps are enabled and which is the default),
and offers **Retry queued notes**.

## Requirements

- Linux/X11 (tested on KDE Plasma 5.27; Wayland not tested)
- PipeWire (`pw-record`, `pactl`) — capture uses `pw-record`, not `parec`
- Python 3.12 + [uv](https://docs.astral.sh/uv/)
- Rust 1.99.1 (only if you build the overlay/tray binaries; `overlay/rust-toolchain.toml` pins it)
- `xprop`, `git`; optionally `kdialog` (fallback preview) and `gdbus` (toasts)
- At least one notes backend:
  - **Notecraft** — the `notecraft-cli` binary
  - **Anchor** — a running Anchor instance and an API token (default URL `http://localhost:3240`)
  - **Markdown folder** — nothing extra

## Install

```sh
git clone <your-repo-url> pushnote && cd pushnote

# Python daemon + CLI
uv venv
uv pip install -e .
mkdir -p ~/.local/bin
ln -sf "$PWD/.venv/bin/pushnote" ~/.local/bin/pushnote

# Overlay + tray (Rune, release build; ~1–2 min the first time)
cd overlay
cargo build --release
install -Dm755 target/release/pushnote-overlay ~/.local/bin/pushnote-overlay
install -Dm755 target/release/pushnote-tray    ~/.local/bin/pushnote-tray
cd ..

# systemd user services
mkdir -p ~/.config/systemd/user
cp packaging/pushnote.service packaging/pushnote-tray.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now pushnote.service pushnote-tray.service
```

Bind the hotkey: **System Settings → Shortcuts → Custom → New → Command**,
Command `pushnote toggle` (or the full path `~/.local/bin/pushnote toggle`),
trigger `Meta+Alt+N`.

Check the install with `pushnote doctor` and `pushnote status`.

> `pushnote` must be on the PATH used by KDE's shortcut runner; if it isn't,
> put `~/.local/bin/pushnote toggle` in the shortcut command.

### Notes apps setup

Open the tray icon → **Settings → Notes apps**. Pick the default app, switch on
the apps you want to use, and fill in their fields (each app is described
below). Enabled apps appear in the overlay destination picker, so if you turn on
both Notecraft and Anchor you can still send any single note to either one.

For Anchor, create a token in Anchor under **Settings → API token** and save it
to a file only you can read:

```sh
install -m 600 /dev/null ~/.config/pushnote/anchor.token
printf '%s' '<token>' > ~/.config/pushnote/anchor.token
```

(The token stays outside `config.toml`; the settings window only stores its
path.)

## Using it

| Where | Keys / controls |
|---|---|
| Anywhere | `Meta+Alt+N` — start recording; while recording: stop; while transcribing/previewing: cancel |
| Preview card | `Enter` save · `Esc` discard · `Ctrl+R` re-record · `Shift+Enter` newline · `Ctrl+D` or click the destination pill to cycle apps |
| Tray | `Pushnote — Idle / Recording…` status, **Settings…**, **Retry queued notes**, **Quit tray** |
| Settings | `Ctrl+S` save · `Esc` close · **Reload** reloads from the daemon |

CLI verbs: `pushnote toggle`, `status`, `cancel`, `retry`, `last`, `sinks`,
`config get`, `config set --file -`, `doctor`, `daemon`.

The recording pill is a small non-activating overlay that stays visible while
pushnote is listening, with a ticking timer.

## Notes app sinks

Each sink writes one bullet per capture, rendered like:

```markdown
- 14:32 — Check the reconnect backoff in the proxy client, it's probably too short for the VPN case.
  `pushnote` · repo `pushnote` · branch `main` · file `client.py` · app `Code`
```

### Notecraft

Uses `notecraft-cli` directly on the notebooks folder (the app doesn't need to
be running). The first capture creates the notebook, a `Daily` section, and a
page titled `YYYY-MM-DD` (Markdown page, `.cmgfm`); later captures append to
that page. Configure notebook name, section, notebooks folder, and page format
(`cmgfm`, `html`, or empty for the app default) in Settings.

### Anchor

A Keep-style self-hosted notes app. Pushnote keeps one rolling note per day
titled `Voice notes — YYYY-MM-DD` and tags it `voice`; captures are appended as
Quill Delta content with optimistic concurrency (`baseVersion`, retry on
conflict). A rejected token (HTTP 401) fails immediately and is never retried —
repeated 401s can trip Anchor's fail2ban. Configure `base_url`, `token_file`,
`tag`, `timeout_s`.

### Markdown folder

Appends to `~/notes/daily/YYYY-MM-DD.md` (configurable directory), creating the
file and a `# YYYY-MM-DD` heading on demand. Each bullet gets an invisible
`<!-- pushnote:id:... -->` marker so retries don't duplicate it.

## Outbox and retries

Every save is enqueued in `~/.local/state/pushnote/outbox.db` before delivery
and delivered by a worker thread. Retryable failures (network, timeout, 5xx, a
sink being down) are retried with backoff `5, 15, 60, 300, 900, 3600` seconds
(configurable). Non-retryable failures (e.g. Anchor token rejected) stay failed
with a toast and wait for **Retry queued notes** (`pushnote retry`) after you
fix the cause. `pushnote status` shows `outbox: N pending, M failed`.

Sinks are idempotent on retry: Notecraft and Markdown carry an invisible note
id marker, Anchor uses `baseVersion` + content dedupe.

## Configuration reference

Settings writes `~/.config/pushnote/config.toml` (full schema, mode 600) and the
daemon applies changes live for the next note. Defaults:

```toml
sink = "notecraft"                      # default notes app (must be in enabled_sinks)
enabled_sinks = ["anchor", "markdown", "notecraft"]   # shown in the destination picker

[audio]
source = ""                             # PipeWire source name; empty = system default
speech_threshold = 350                  # int16 RMS threshold for speech detection
silence_hold_ms = 1500                  # auto-stop after this much silence
max_seconds = 300                       # hard recording cap
keep_audio = false                      # delete the temp WAV after a save
startup_skip_s = 0.6                    # ignore pw-record's start click

[stt]
model = "large-v3-turbo"                # any faster-whisper model
device = "cuda"                         # cuda | cpu
compute_type = "float16"                # float16 | int8_float16 | int8 | float32
language = "en"

[preview]
mode = "overlay"                        # overlay | auto | kdialog | none
timeout_s = 30                          # idle auto-save (overlay handles it)
overlay_bin = ""                        # explicit path to pushnote-overlay

[outbox]
poll_seconds = 2.0
backoff_s = [5, 15, 60, 300, 900, 3600]

[sinks.markdown]
dir = "~/notes/daily"

[sinks.notecraft]
notebook = "Pushnote"
section = "Daily"
notebooks = ""                          # empty = notecraft's default notebooks folder
page_format = "cmgfm"                   # cmgfm | html | "" (notebook default)

[sinks.anchor]
base_url = "http://localhost:3240"
token_file = "~/.config/pushnote/anchor.token"
tag = "voice"
timeout_s = 10
```

The temp recording lives in `$XDG_RUNTIME_DIR/pushnote/`, state (outbox,
`last.json`, logs) in `~/.local/state/pushnote/`, and the daemon socket at
`$XDG_RUNTIME_DIR/pushnote.sock`.

`.pushnote.toml` in a repo root can list `terms = ["cobra-fang", ...]` to bias
transcription vocabulary.

## Privacy

- Audio is captured, transcribed and deleted on the same machine; with
  `keep_audio = false` the temp WAV is removed after save.
- Transcripts leave the machine only if you send a note to Anchor.
- Logs record lengths, timings and statuses — not transcript text.
- Context metadata (app, window title, repo, branch, file, cwd) is shown in
  the preview before anything is written.

## Troubleshooting

- **`pushnote doctor`** checks binaries, config, source, CUDA/model cache,
  Notecraft CLI, Anchor reachability and token presence, and the daemon socket.
- **No sound captured / mic is quiet**: some headsets (e.g. some headsets)
  report very low levels — the daemon normalizes before transcription, but
  `speech_threshold` may need lowering or raising for your mic. Don't use
  `parec`: on PipeWire it can return silence; pushnote uses `pw-record`.
- **Hotkey does nothing**: the KDE custom shortcut command must be something
  the shortcut runner can execute — use `~/.local/bin/pushnote toggle` if
  `pushnote` isn't on its PATH.
- **No preview card**: `pushnote doctor` shows `overlay: ... [found]`. If the
  binary is missing the daemon falls back to kdialog or save-as-is
  (`preview.mode`).
- **Anchor says token rejected**: 401 isn't retried; check
  `~/.config/pushnote/anchor.token`, then **Retry queued notes**.
- **Tray missing**: `systemctl --user status pushnote-tray`; Plasma needs its
  system tray (StatusNotifierItem host) running.
- Logs: `journalctl --user -u pushnote -u pushnote-tray`, plus
  `~/.local/state/pushnote/pushnote.log`.

## Development

```sh
.venv/bin/pytest -q                                  # 220 tests
cd overlay && cargo test && cargo build --release    # overlay + tray (Rune)
```

- `src/pushnote/` — daemon, CLI, state machine, capture (`pw-record`), STT,
  context providers, sinks (`markdown`, `notecraft`, `anchor`), router, outbox,
  X11 focus return.
- `overlay/` — Rust binaries: `pushnote-overlay` (preview card) and
  `pushnote-tray` (tray, settings window, recording pill); see
  `overlay/README.md` and `overlay/TRAY.md`.
- `spikes/` — M0 STT spike and M3 Anchor smoke script.
- `DESIGN.md` — design doc, decisions and protocol notes.
