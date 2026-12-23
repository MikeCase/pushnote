# Pushnote

A push-to-talk scratchpad for the desktop. Press a hotkey anywhere, say the
thought, check the transcript in a small overlay card, hit Enter — and it lands
as a dated bullet in your notes app, tagged with the repo, branch, file and
window you were looking at.

Everything runs locally. Audio never leaves the machine; the only network hop
is to a self-hosted [Anchor](#anchor) instance if you enable that sink.

The full design notes live in [DESIGN.md](DESIGN.md).

## How it works

1. **Press `Meta+Alt+N`** (the default; change it in the tray → **Settings →
   Hotkey**). A recording pill appears near the top of the screen and a snapshot
   of the active window, repo, branch, file, selected text and (with the
   browser extension) page URL is taken.
2. **Speak.** Recording auto-stops after 1.5 s of silence, or press the hotkey
   again. A hard cap (5 min) guards against a forgotten mic.
3. **Local transcription** with `faster-whisper` (`large-v3-turbo` on CUDA,
   with a CPU fallback), biased with the repo/branch/filename and any
   `.pushnote.toml` glossary terms.
4. **Preview card** (a small Rune overlay, top-centre): editable transcript
   pre-selected, context chips, and `→ Markdown folder ⌄`. **Enter** saves, **Esc**
   discards, **Ctrl+R** re-records, **Ctrl+D** or clicking the pill cycles the
   destination for this note, **Shift+Enter** adds a newline. 30 s of idle
   auto-saves the text as-is.
5. **Delivery** goes through a SQLite outbox with retry/backoff, so a notes app
   being down or a network blip doesn't lose the note.

A tray icon shows the daemon state, opens the **Settings** window (full
configuration, including which notes apps are enabled and which is the default),
and offers **Retry queued notes**.

## Requirements

- Linux/X11 (tested on KDE Plasma 5.27; Wayland not tested) or
  Windows 10/11 (beta)
- PipeWire (`pw-record`, `pactl`) — capture uses `pw-record`, not `parec`
- Python 3.12 — provisioned by the installer via [uv](https://docs.astral.sh/uv/); the `.deb` bundles a relocatable venv and needs system `python3.12`
- Rust 1.99.1 — only to build the overlay/tray from source; prebuilt binaries ship in GitHub Releases (`overlay/rust-toolchain.toml` pins the version)
- `xprop`, `git`; optionally `kdialog` (fallback preview) and `gdbus` (toasts)
- At least one notes backend — a fresh install starts with the **Markdown /
  Obsidian folder** sink enabled; add other apps in Settings → Notes apps:
  - **Markdown / Obsidian folder** — nothing extra
  - **Notecraft** — the `notecraft-cli` binary (on Windows, `notecraft-cli.exe`
    from the NoteCraft desktop app is auto-detected in its default install
    folder, `C:\Program Files\NoteCraft`, even if it isn't on PATH)
  - **Anchor** — a running Anchor instance and an API token (default URL `http://localhost:3240`)
  - **Command / Webhook** — anything with a CLI or an HTTP endpoint
  - **Plugins** — drop a Python file in `~/.config/pushnote/plugins/`

## Install

### One command (per-user, no sudo)

```sh
curl -fsSL https://raw.githubusercontent.com/MikeCase/pushnote/main/scripts/install.sh | sh
```

Downloads the latest GitHub Release (prebuilt `pushnote-overlay` + `pushnote-tray`,
no Rust needed), creates an isolated Python venv under `~/.local/share/pushnote/venv`,
installs the `pushnote` CLI into `~/.local/bin`, adds the systemd user units, icons
and desktop entry, starts the services and runs `pushnote doctor`.

From a checkout, run `./scripts/install.sh` (it builds the overlay/tray with
Cargo if prebuilt binaries aren't available). `--update` reinstalls over the
existing installation; `--uninstall` removes the app while keeping config,
state and recordings (`--purge` removes those too).

### Or the .deb (Pop!_OS / Ubuntu / Debian)

Download `pushnote_<version>_amd64.deb` from
[Releases](https://github.com/MikeCase/pushnote/releases/latest) and:

```sh
sudo apt install ./pushnote_0.2.5_amd64.deb
systemctl --user daemon-reload
systemctl --user enable --now pushnote.service pushnote-tray.service
```

The `.deb` installs `/usr/bin/pushnote`, `pushnote-overlay`, `pushnote-tray`,
the venv in `/opt/pushnote/venv`, icons, a desktop entry, user units in
`/usr/lib/systemd/user`, and the license/notices in `/usr/share/doc/pushnote`.
Config, state and recordings stay per-user.

### Windows 10/11 (beta)

Download `Pushnote-Setup-<version>.exe` from
[Releases](https://github.com/MikeCase/pushnote/releases/latest) and run it.
It's a per-user install, no admin prompt, same layout and requirements as the
zip installer below (Python 3.12+ or [uv](https://docs.astral.sh/uv/) must be
on PATH). The optional "NVIDIA GPU runtime" task installs the CUDA wheels
into the venv for faster transcription on NVIDIA cards; skip it otherwise.
The installer is unsigned, so SmartScreen may ask you to confirm before it
runs. Uninstall from Settings → Apps → Pushnote; config, state and kept audio
stay put (run `install.ps1 -Uninstall -Purge` if you want those gone too; your
notes folders are never touched). If installation fails, the log is at
`%LOCALAPPDATA%\pushnote\install.log`.

Prefer the script? Download `pushnote-windows-x86_64.zip` from
[Releases](https://github.com/MikeCase/pushnote/releases/latest), extract it,
and in PowerShell run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

The setup exe wraps the same zip and script, so either path gives you the
same install. From a checkout, run `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`
(it uses prebuilt exes from `overlay\target\release` or `dist\`, or builds the
wheel/exes itself). The installer creates a per-user install under
`%LOCALAPPDATA%\Programs\pushnote` with an isolated Python venv and the
`pushnote-overlay.exe` / `pushnote-tray.exe` GUI binaries, adds a `pushnote.cmd`
shim to your user PATH, creates Startup and Start Menu shortcuts (the daemon
runs hidden via `pythonw.exe`), and starts them. It needs Python 3.12+ or
[uv](https://docs.astral.sh/uv/) on PATH.

Options: `-Update`, `-Uninstall`, `-Purge` (also removes config/state/kept
audio; never notes folders), `-Gpu` (installs the optional NVIDIA CUDA wheels
into the venv — not bundled), `-InstallDir <dir>`, `-NoStartup`, `-NoStart`,
`-FromArchive <path|url>`, `-Help`.

Config lives in `%APPDATA%\pushnote\config.toml`, state/logs in
`%LOCALAPPDATA%\pushnote\`, recordings in `%LOCALAPPDATA%\pushnote\audio` when
`keep_audio` is on. See [Windows notes](#windows-notes) for platform
differences.

### Set your hotkey and notes apps

Open the tray icon → **Settings**. Under **Hotkey**, click **Record shortcut**
and press your chord (default `Meta+Alt+N`, e.g. `Ctrl+Alt+N`). The tray grabs
the global shortcut itself over X11 — no KDE custom shortcut needed. Under
**Notes apps**, add the apps you use (see below).

Check the install with `pushnote doctor` and `pushnote status`.

### Notes apps setup

Open the tray icon → **Settings → Notes apps**. A fresh config has one notes
app: **Markdown folder** (`~/notes/daily`). Each configured notes app is a
card: name, type, enabled switch, **Default**, **Remove**. **Add notes app**
opens a chooser of available types (Markdown/Obsidian folder, Notecraft, Anchor,
Command, Webhook, plus any plugins you've installed) and adds a new instance
pre-filled with that type's default fields — use it to add Notecraft or Anchor
when you want them. You can have several instances of
the same type (e.g. two vaults). Enabled instances appear in the overlay
destination picker (default first), so if you enable both Notecraft and Anchor
you can still send any single note to either one; the default gets Enter.

For Anchor, create a token in Anchor under **Settings → API token** and save it
to a file only you can read:

```sh
install -m 600 /dev/null ~/.config/pushnote/anchor.token
printf '%s' '<token>' > ~/.config/pushnote/anchor.token
```

On Windows the default path is `%APPDATA%\pushnote\anchor.token`
(`C:\Users\<you>\AppData\Roaming\pushnote\anchor.token`), which is what the
Settings field is pre-filled with.

(The token stays outside `config.toml`; the settings window only stores its
path.)

## Using it

| Where | Keys / controls |
|---|---|
| Anywhere | `Meta+Alt+N` (configurable in Settings → Hotkey) — start recording; while recording: stop; while transcribing/previewing: cancel |
| Preview card | `Enter` save · `Esc` discard · `Ctrl+R` re-record · `Shift+Enter` newline · `Ctrl+D` or click the destination pill to cycle apps |
| Tray | `Pushnote — Idle / Recording…` status, **Settings…**, **Retry queued notes**, **Quit tray** |
| Settings | `Ctrl+S` save · `Esc` close · **Reload** reloads from the daemon |

CLI verbs: `pushnote toggle`, `status`, `cancel`, `retry`, `last`, `sinks`,
`config get`, `config set --file -`, `doctor`, `daemon`.

Settings → **Speech to text** shows which models are already downloaded and has
a **Download** button for the selected model (the daemon fetches it in the
background via faster-whisper's Hugging Face cache, `~/.cache/huggingface/hub`
by default; `pushnote doctor` lists cached/missing models).

The recording pill is a small non-activating overlay that stays visible while
pushnote is listening, with a ticking timer.

The tray icon is the pushnote mark (a dark note tile with amber voice bars;
recording swaps the bars for a lit amber dot), and `pushnote-tray --settings`
(used by the desktop entry) hands off to the running tray so there is only one
tray per session. The full-colour app icon is used for the Settings
window/taskbar icon and the launcher entry.

## Context

At hotkey press Pushnote snapshots:

- **Timestamp + hostname** and the active **app / window title**
  (`WM_CLASS`, `_NET_WM_NAME`).
- **Terminal / editor**: the foreground process's cwd → git repo, branch, and
  filename from the window title.
- **Selected text**: on Linux, the X11 PRIMARY selection (mouse drags and most
  keyboard selections), read via Xlib with `xsel` fallback (which handles INCR
  large selections); on Windows, Pushnote briefly copies the focused app's
  selection with Ctrl+C, reads the clipboard, and restores the previous text
  clipboard (see [Windows notes](#windows-notes)). Capped at 1000 chars. Shown
  as a `selection “…”` chip and saved as a markdown blockquote under the
  bullet.
- **Browser URL**: X11 doesn't expose a tab's URL, so the optional MV3 extension
  in [`browser-extension/`](browser-extension/) reports the active `http(s)` tab
  to a loopback-only bridge (`127.0.0.1:3947`; requires the extension and skips
  non-browser windows and incognito). Saved in the metadata suffix as
  `url \`https://…\`` and shown as a `url` chip.
- **Glossary**: a repo-root `.pushnote.toml` with `terms = [...]` biases
  transcription vocabulary.

Every provider fails soft — a note is never blocked on context. Selected text
and URL are captured only when you press the hotkey, never in the background.

To install the browser URL bridge: open `brave://extensions` (or
`chrome://extensions`), enable **Developer mode**, **Load unpacked**, and pick
the `browser-extension/` folder (Firefox: `manifest.firefox.json`; see
`browser-extension/README.md`). `curl http://127.0.0.1:3947/health` confirms the
daemon bridge is up.

## Notes app sinks

Each sink writes one bullet per capture, rendered like:

```markdown
- 14:32 — Check the reconnect backoff in the proxy client, it's probably too short for the VPN case.
  `pushnote` · repo `pushnote` · branch `main` · file `client.py` · app `Brave` · url `https://example.com/article`
  > the selected text, if any
```

### Markdown / Obsidian folder

Appends to `<folder>/YYYY-MM-DD.md`, creating the file and a `# YYYY-MM-DD`
heading on demand. Point `dir` at a plain folder (`~/notes/daily`) or at an
Obsidian daily-notes folder inside a vault — Obsidian picks the file up like
any other Markdown note. Each bullet gets an invisible `<!-- pushnote:id:... -->`
marker so retries don't duplicate it.

### Notecraft

Uses `notecraft-cli` directly on the notebooks folder (the app doesn't need to
be running). The first capture creates the notebook, a `Daily` section, and a
page titled `YYYY-MM-DD` (Markdown page, `.cmgfm`); later captures append to
that page. Configure notebook name, section, notebooks folder, and page format
(`cmgfm`, `html`, or empty for the app default) in Settings. An empty notebooks
folder means NoteCraft's default notebooks folder on every OS. The CLI is found
on `PATH`; on Windows, if it isn't there, Pushnote also checks NoteCraft's
default install folders (`%ProgramFiles%\NoteCraft`,
`%ProgramFiles(x86)%\NoteCraft`, `%LOCALAPPDATA%\Programs\NoteCraft`,
`%LOCALAPPDATA%\NoteCraft`). `pushnote doctor` prints the resolved path.

### Anchor

A Keep-style self-hosted notes app. Pushnote keeps one rolling note per day
titled `Voice notes — YYYY-MM-DD` and tags it `voice`; captures are appended as
Quill Delta content with optimistic concurrency (`baseVersion`, retry on
conflict). A rejected token (HTTP 401) fails immediately and is never retried —
repeated 401s can trip Anchor's fail2ban. Configure `base_url`, `token_file`,
`tag`, `timeout_s`.

### Command

Runs your own executable with the note JSON on stdin (arguments parsed with
shell-style quoting, no shell; `~` expanded in the program path). Exit 0 means
saved; non-zero or a timeout is retried by the outbox, a missing program is
non-retryable. Payload:

```json
{
  "id": "uuid",
  "created_at": "2026-12-22T14:59:51-06:00",
  "text": "the transcript",
  "context": {"app": "Code", "title": "...", "repo": "pushnote", "branch": "main", "file": "client.py", "cwd": "/home/you/code/pushnote", "timestamp": "...", "hostname": "...", "url": "https://…", "selection": "selected text"},
  "bullet": "- 14:59 — the transcript\n  `pushnote` · ...",
  "source": "pushnote"
}
```

This is the escape hatch for anything with a script — e.g. a `gkeepapi`
Google Keep script or `gcalcli`-style CLI.

### Webhook

POSTs the same JSON payload to a URL with optional custom headers (a JSON
object string, e.g. `{"Authorization":"Bearer ..."}`). 2xx = saved; 401/403 and
other 4xx are non-retryable (except 408/429); 5xx and network errors retry.
Handy for Google Apps Script web apps, n8n, or your own bridge. Header values
never appear in logs.

### Plugins

Drop a Python file in `~/.config/pushnote/plugins/` (or set
`PUSHNOTE_PLUGINS_DIR`). It registers a new sink type with a field schema, and
the Settings window renders its fields and offers it in **Add notes app**
automatically:

```python
from pushnote.sinks import register, Receipt, SinkError

@register("myapp", label="My App", description="Where the note goes",
          fields=[{"key": "endpoint", "label": "Endpoint", "type": "text",
                   "default": "", "required": True}])
class MyAppSink:
    name = "myapp"
    def __init__(self, endpoint=""):
        self.endpoint = endpoint
    def add_note(self, note):
        # note.id / note.created_at / note.text / note.context
        # -> Receipt(id=..., path=..., url=...) or raise SinkError("...", retryable=True)
        return Receipt(id=note.id)
```

Field types are `text`, `number`, `bool`, and `choice`
(`options: [{"value": "...", "label": "..."}]`). A broken plugin is logged and
ignored; `pushnote doctor` lists loaded plugin types. See
[`docs/plugins.md`](docs/plugins.md) for the full plugin API guide and
[`examples/plugins/example_sink.py`](examples/plugins/example_sink.py) for a
working plugin.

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
sink = "markdown"                       # default instance id (must be enabled)

[audio]
source = ""                             # PipeWire source name; empty = system default
speech_threshold = 350                  # int16 RMS threshold for speech detection; a manual stop still transcribes >=0.3s below it
silence_hold_ms = 1500                  # auto-stop after this much silence
max_seconds = 300                       # hard recording cap
keep_audio = false                      # keep the WAV after a save (moved to keep_dir)
keep_dir = "~/.local/share/pushnote/audio"  # where kept recordings go (YYYY-MM-DD_HHMMSS_<id>.wav)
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

[updates]
auto_check = true                       # daily GitHub Release check; false disables

[sinks.markdown]                        # the only default instance
type = "markdown"
label = "Markdown folder"
enabled = true
dir = "~/notes/daily"

# Add Notecraft, Anchor or other apps via Settings → Notes apps → Add notes app.
# Their config blocks look like this:
#
# [sinks.notecraft]                     # instance id; add as many as you like
# type = "notecraft"
# label = "Notecraft"
# enabled = true
# notebook = "Pushnote"
# section = "Daily"
# notebooks = ""                        # empty = NoteCraft's default notebooks folder (any OS)
# page_format = "cmgfm"                 # cmgfm | html | "" (notebook default)
#
# [sinks.anchor]
# type = "anchor"
# label = "Anchor"
# enabled = true
# base_url = "http://localhost:3240"
# token_file = "~/.config/pushnote/anchor.token"
# tag = "voice"
# timeout_s = 10
#
# Example extra instances:
# [sinks.obsidian]
# type = "markdown"
# label = "Obsidian"
# enabled = true
# dir = "~/Vault/Daily"
#
# [sinks.my-keep]
# type = "command"
# label = "Google Keep"
# enabled = true
# command = "~/bin/add-to-keep"
# timeout_s = 15
```

Old-format configs (blocks without `type`) are migrated on load; the Settings
window rewrites the file in this schema on Save. Each instance has `type`,
`label`, `enabled` plus its type's fields (`meta.sink_types` from
`pushnote config get` lists every type and field schema).

The temp recording lives in `$XDG_RUNTIME_DIR/pushnote/`, state (outbox,
`last.json`, logs) in `~/.local/state/pushnote/`, and the daemon socket at
`$XDG_RUNTIME_DIR/pushnote.sock`.

`.pushnote.toml` in a repo root can list `terms = ["cobra-fang", ...]` to bias
transcription vocabulary.

### Windows notes

On Windows there is no kdialog, so `preview.mode` accepts `overlay`, `auto`,
or `none` only (`kdialog` is rejected by config validation). When no overlay
binary is available, preview falls back to save-as-is. Desktop notifications
are log-only for now.

Selected text on Windows uses the clipboard: when the hotkey fires, Pushnote
waits for the hotkey modifiers to be released, saves any previous clipboard
text, sends Ctrl+C to the foreground app, reads the copied text, and restores
the saved text. It skips capture when a Pushnote window is focused. Caveats:
it doesn't work in elevated apps (Windows UIPI blocks input injection from a
non-elevated process) or in apps that don't implement Ctrl+C; some editors
copy the current line when nothing is selected; and non-text clipboard formats
(images, files) can't be restored. If the clipboard had no text before, the
copied selection stays in the clipboard.

GPU transcription on Windows is optional. faster-whisper needs NVIDIA's CUDA
runtime DLLs (`cublas64_12.dll`, `cudnn64_9.dll`), which CTranslate2 can't find
in `site-packages` on its own — pushnote registers their directories with the
loader when a non-CPU device loads. Install them into the venv with
`uv pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` (or
`pip install .[gpu-win]`); without them transcription falls back to CPU
automatically. These NVIDIA packages are not bundled with Pushnote or its
installers — they are downloaded by your package manager and governed by
NVIDIA's own license terms (CUDA EULA / cuDNN license), not Pushnote's MIT
license. Set `PUSHNOTE_CUDA_DLL_DIRS` (`;`-separated) to point at the DLL
directories if they live somewhere else.

## Updates

Pushnote checks for new versions from GitHub Releases. The daemon runs one
check in the background at startup and every 24 hours when
`[updates] auto_check = true` (the default). Each check makes a single
unauthenticated request to the GitHub Releases API for this repo — no
identifiers, telemetry or notes leave the machine. Disable it with
`[updates] auto_check = false` (Settings writes this) or
`PUSHNOTE_DISABLE_UPDATE_CHECK=1` in the daemon's environment.

Settings → **Updates** shows the current version, the latest release tag and
when it was last checked, with **Check now** and the install action when a
newer release exists.

An update only counts as available once the release has the files this
platform needs: `Pushnote-Setup-<version>.exe` and `SHA256SUMS-windows` on
Windows, or `pushnote-linux-x86_64.tar.gz`, `pushnote_<version>_amd64.deb` and
`SHA256SUMS` on Linux. The release workflow publishes the GitHub release from
the Linux job before the Windows job uploads its files, so for a while a newer
tag exists without Windows downloads. The check result then says
`has_update: false` with `pending: true`, and Settings shows that the release
is still being published instead of offering an install. Check again in a few
minutes.

- **Windows:** **Install** downloads `Pushnote-Setup-<version>.exe` to
  `%LOCALAPPDATA%\pushnote\updates\`, verifies its SHA-256 against the
  release's `SHA256SUMS-windows` asset when present, then launches the
  installer detached with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`.
  Pushnote restarts itself when the installer finishes.
- **Linux (.deb install):** **Download** fetches
  `pushnote_<version>_amd64.deb` into `~/Downloads/Pushnote/`, verifies it
  against the release `SHA256SUMS` when present, and shows the command to
  run: `sudo apt install <path>`. Pushnote never runs `sudo` for you.
- **Linux (per-user install):** **Download** fetches
  `pushnote-linux-x86_64.tar.gz` into `~/Downloads/Pushnote/`, verifies it,
  and shows a command that extracts `scripts/install.sh` from the tarball and
  runs it with `--update --from-archive <path>`.

The download is verified against the published checksum when one is
available; a mismatch discards the file and reports an error. Checksum
download failures are reported as errors too, never silently accepted.
Failed checks (offline, rate-limited) are reported in the pane and retried on
the next start or **Check now**; nothing installs without a newer release.

## Privacy

- Audio is captured, transcribed and deleted on the same machine; with
  `keep_audio = false` the temp WAV is removed after save. With
  `keep_audio = true` the WAV is moved out of tmpfs into `~/.local/share/pushnote/audio`
  (`audio.keep_dir`) as `YYYY-MM-DD_HHMMSS_<id>.wav` (0600), and its path is
  recorded in `last.json` / `pushnote last`.
- Transcripts leave the machine only if you send a note to Anchor.
- Logs record lengths, timings and statuses — not transcript text.
- Context metadata (app, window title, repo, branch, file, cwd, selected text,
  browser URL) is shown in the preview before anything is written; selected text
  and URLs are only read when you press the hotkey.
- Update checks contact `api.github.com` once per day (or on demand) for the
  latest release, and install/download fetches the matching GitHub release
  asset and `SHA256SUMS*` file. Disable with `[updates] auto_check = false` or
  `PUSHNOTE_DISABLE_UPDATE_CHECK=1`. No personal data is sent.

## Troubleshooting

- **`pushnote doctor`** checks binaries, config, source, CUDA/model cache,
  Notecraft CLI, Anchor reachability and token presence, and the daemon socket.
- **No sound captured / mic is quiet**: some headsets (a quiet mic is common)
  report very low levels — the daemon normalizes before transcription, but
  `speech_threshold` may need lowering or raising for your mic. Pressing the
  hotkey to stop manually always transcribes the captured audio (down to
  0.3 s), even if it never crossed `speech_threshold`; only silence auto-stop
  or `max_seconds` with no speech discards the clip. Don't use `parec`: on
  PipeWire it can return silence; pushnote uses `pw-record`.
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

## Landing page

The GitHub Pages site lives in `site/` (self-contained static HTML/CSS/JS, no
build step) and deploys via `.github/workflows/pages.yml` on pushes to `main`.
Enable it once in the repository: **Settings → Pages → Build and deployment →
Source: GitHub Actions**. The site deploys to
`https://mikecase.github.io/pushnote/`.

## Development

```sh
.venv/bin/pytest -q                                  # 335 tests
cd overlay && cargo test && cargo build --release    # overlay + tray (Rune)
```

- `src/pushnote/` — daemon, CLI, state machine, capture (`pw-record`), STT,
  context providers, sinks (`markdown`, `notecraft`, `anchor`), router, outbox,
  X11 focus return.
- `overlay/` — Rust binaries: `pushnote-overlay` (preview card) and
  `pushnote-tray` (tray, settings window, recording pill); see
  `overlay/README.md` and `overlay/TRAY.md`.
- `spikes/` — M0 STT spike and M3 Anchor smoke script.
- `browser-extension/` — companion extension that reports the active tab URL.
- `docs/plugins.md` — guide to writing a sink plugin.
- `docs/release-notes/` — short user-facing release notes, one file per tag; the release workflow publishes them as the release body.
- `docs/android.md` — plan for the standalone Android app (not built yet).
- `examples/plugins/` — working example plugin.
- `site/` — the landing page (GitHub Pages via `.github/workflows/pages.yml`).
- `DESIGN.md` — design doc, decisions and protocol notes.

## License

[MIT](LICENSE) © Mike Case.

Third-party components bundled with Pushnote or installed with it — Python
runtime packages, the Rust crates behind the overlay and tray (including Rune
and its embedded fonts), FFmpeg bundled in PyAV, the speech models downloaded
at runtime, and the optional NVIDIA GPU packages — are documented in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), with summary tables and full
license texts/notices. Regenerate that file with
`.venv/bin/python scripts/generate_notices.py` after a dependency bump.
