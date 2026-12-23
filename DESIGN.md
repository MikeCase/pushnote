# Pushnote — design doc

A push-to-talk scratchpad for the desktop. Hit a hotkey, say the thing, confirm
the transcript, and it lands as a dated bullet in whatever note app(s) you use —
tagged with the repo, branch, file, and window you were looking at when you
pressed the key.

Working title: `pushnote`. Nothing here is committed yet; this is the "is
this a good idea and what shape should it take" pass.

## 1. What it is, what it isn't

**It is:** one small local daemon + a global hotkey + a ~2-second preview
overlay. Everything runs on this machine; the only network hop is to the
self-hosted Anchor on the local network (optional sink).

**It isn't:** a meeting transcriber, a screen recorder, an always-listening
assistant, or a cloud service. No audio leaves the box. No OCR of the screen in
v1.

Decisions already made (from the intake):

- **Capture:** hotkey toggle (press to start, press to stop), then a quick
  preview to confirm or fix before filing. Not fire-and-forget.
- **Shape:** daily note bullets — one bullet per capture, with context metadata.
- **Destinations:** pluggable sinks. Notecraft and Anchor first; more later.
  Obsidian/Joplin are installed on this machine but not in use, so they're not
  targets (the generic markdown sink happens to be Obsidian-compatible anyway).

## 2. Environment it was developed on

| Thing | State |
|---|---|
| Session | KDE Plasma 5.27, X11 (not Wayland) |
| Audio | PipeWire; a USB headset microphone (`pw-record`, 16 kHz mono capture) |
| GPU | NVIDIA GPU (8 GB) on the dev desktop; CPU fallback also works |
| Runtimes | Python 3.12, `uv`, Node, cargo |
| X11 tools | `xprop`, `xwininfo` |
| Audio tools | `pw-record`, `parec`, `pw-dump`, `ffmpeg` |
| Notecraft | `notecraft` + `notecraft-cli` installed; notebooks folder is configurable |
| Anchor | self-hosted Anchor 0.18.1 on the local network (default port 3240) |
| Hotkey | X11 global shortcut via the tray (earlier prototypes used a KDE custom shortcut) |

## 3. The flow

1. Press the hotkey. Daemon starts capturing from the headset mic and shows a
   small recording indicator (overlay chip near the top-center or a tray icon
   change — pick in build; the indicator must be visible without stealing
   focus). Optional soft blip on start/stop.
2. Speak. Press the hotkey again to stop. (A silence timeout can auto-stop
   after ~2s of no speech, and a hard cap at 5 minutes. A manual stop keeps
   and transcribes the capture even below `speech_threshold`, down to 0.3 s.)
3. Transcription runs on the 4060 with a prompt biased by the context snapshot
   taken at press time. Target: under ~2s for a 20-second note, model kept warm
   in the daemon.
4. Preview overlay appears: editable transcript (text pre-selected), context
   chips (`repo · branch · file · app`), destination picker (single-choice,
   default from config — e.g. Notecraft; press to switch to Anchor for this
   note), and three actions: **Enter** save, **Esc** discard, **Ctrl+R**
   re-record. A 30-second idle timeout auto-saves the text as-is so a
   forgotten preview doesn't block the daemon.
5. On save, the formatter renders the bullet and the router writes it to the
   active sink (the configured default, or the one picked in the preview). A
   short toast names where it went. If the sink fails, the note goes to a local
   outbox and retries with backoff; nothing is lost.

State machine: `idle → recording → transcribing → reviewing → saving → idle`,
with `cancel` from any state. Only one capture at a time; pressing the hotkey
while recording stops it, while transcribing/reviewing cancels the in-flight
note (with a confirm-free "discard" since nothing has been written yet).

## 4. Context capture

Snapshot is taken **when the hotkey is pressed**, not when the note is saved —
that's what you were actually looking at.

What we collect, cheapest first:

- **Timestamp** (local, America/Chicago), hostname.
- **Active window**: title and WM_CLASS via `xprop -root _NET_ACTIVE_WINDOW`
  then `xprop -id <id> WM_NAME _NET_WM_NAME WM_CLASS _NET_WM_PID`. On X11 this
  is reliable. This alone gives app + usually the open file.
- **Terminal**: if WM_CLASS is a terminal (konsole, alacritty, kitty, wezterm,
  xterm, ghostty…), resolve the foreground process under the terminal's PID and
  read `/proc/<pid>/cwd`. From the cwd: git top-level, current branch, remote
  slug. This covers "I'm in a shell in the repo" and most TUI editors.
- **Editor**: for GUI editors, parse the filename from the window title and
  take the repo from the process cwd. Line numbers need per-editor hooks; skip
  in v1.
- **OpenCode / OpenChamber**: window title + process cwd usually identify the
  project directory; session id is not reliably exposed. v1 treats it like any
  other app (title + cwd → repo). If OpenChamber later exposes the active
  session path, it slots in as another provider.
- **Browser**: window title only in v1.

The snapshot is shown in the preview as chips so you can see what got attached
before it's written. If a provider errors, it just contributes nothing — a note
is never blocked on context.

**Vocabulary for STT biasing** comes from the same snapshot: repo name, branch,
current filename, plus an optional per-repo `.pushnote.toml` with a
`terms = ["cobra-fang", "kwriteconfig5", ...]` list. That's the main fix for
Whisper mangling identifiers. Later: harvest identifiers from the open file
with a cheap regex.

## 5. Speech-to-text

- **Engine:** `faster-whisper` (CTranslate2) on CUDA, `float16`, model
  `large-v3-turbo` (fallback `distil-large-v3` or CPU `small` if CUDA misbehaves).
  The model stays loaded in the daemon — cold load is the only slow part.
  On Windows the `nvidia-*-cu12` wheel DLL dirs (`cublas`, `cudnn`,
  `cuda_nvrtc`) are registered with `os.add_dll_directory` + `PATH` before
  loading for a non-CPU device (`src/pushnote/cuda_dll.py`); `gpu-win` extra
  in `pyproject.toml`, CPU fallback unchanged.
- **Audio path:** capture 16 kHz mono s16 from the configured PipeWire source
  via `pw-record` (verified in M0 — see below). Buffer in memory to a temp WAV
  in `$XDG_RUNTIME_DIR/pushnote/`.
- **M0 findings (spike on the dev desktop, `spikes/m0/spike.py`):**
  - `pw-record --format s16 --channels 1 --rate 16000 --target <source>` works;
    `parec` on this PipeWire setup returned only near-silence (no voice even at
    48 kHz), so the daemon should use `pw-record`, not `parec`.
  - `pw-record` emits a single large click at stream start (peak near full
    scale) — ignore the first ~0.5 s, and don't use raw RMS > threshold alone
    for speech detection without skipping it.
  - The test headset mic is quiet: conversational speech sits around rms
    ~0.01–0.02 full-scale (peaks ~0.1), with background noise ~0.001. Peak
    normalize (DC-remove → scale to 0.9) before STT/VAD; raw level is too low
    for reliable VAD.
  - Latency on the RTX 4060: `large-v3-turbo` float16 loads in ~1.7 s (kept
    warm in the daemon); transcribing a 2.6 s clip took ~0.5 s (RTF ~0.2).
    Well inside the target.
  - faster-whisper 1.2.1 + PyAV 19.1 fails in `decode_audio` (`metadata_errors`
    kwarg removed) — decode WAV with stdlib `wave` + numpy and pass the float32
    array to `transcribe()` (also avoids a PyAV dependency at runtime).
- **VAD:** Silero VAD (bundled with faster-whisper) to trim leading/trailing
  silence and to reject empty clips ("silence → discard, no preview").
  This also kills Whisper's habit of hallucinating "Thank you." on silence.
- **Prompt bias:** `initial_prompt` assembled from the context snapshot and
  glossary, kept short (≤ ~200 tokens): repo, branch, file, a handful of terms.
- **Language:** English, fixed for now.
- **Alternatives considered:** whisper.cpp (bundled in Notecraft, good but
  another build to maintain; faster-whisper is pip-installable and fast on the
  4060), cloud STT (rejected — audio should stay local), Parakeet/NeMo (no
  reason to add a second runtime for a v1).
- **Notecraft already ships local dictation.** `notecraft-cli` has
  `voice.start/stop/draft.set/commit` and `page.transcript` — reviewed local
  dictation into a page, using a bundled `whisper-cli`. That's useful for
  in-app capture but it's tied to a running NoteCraft window with an insertion
  ticket, and it doesn't do global hotkeys, cross-app context, or filing into a
  daily note. So the daemon owns capture + STT; Notecraft is a sink, not the
  engine. (If we'd rather avoid a second Whisper install, the daemon could
  shell out to Notecraft's `whisper-cli` binary — note as an option, not a
  dependency.)

## 6. Note shape

One bullet per capture, appended to today's daily note. Rendered form:

```markdown
- 14:32 — Check the reconnect backoff in the proxy client, it's probably too short for the VPN case.
  `pushnote` · repo `acme/service` · branch `fix/backoff` · file `client.py` · app `Code`
```

- Time is local 24h; the date comes from the daily note's own heading.
- Metadata is a compact suffix line in backticks so it's unobtrusive in reading
  view and greppable (`repo \`x\``).
- The transcript is stored verbatim after the user's edits. Optional "tidy"
  (LLM cleanup) is a later action in the preview, not automatic.
- A note with no context renders just the time and text.

**Daily note mapping per sink:**
- *Notecraft*: a `Daily` section with one page per day (title `2026-12-22`),
  created on first note of the day; bullets appended to the page body.
- *Anchor*: Anchor is a Keep-style card app, not a folder of pages — so the
  daily note is one note titled `Voice notes — 2026-12-22`, created on the first
  capture of the day, with each bullet appended to its content (Quill Delta).
  See §7.2.
- *Markdown folder* (the default; Notecraft and Anchor are added through
  Settings → Add notes app): `~/notes/daily/2026-12-22.md`, create-on-demand,
  append atomically.

## 7. Sinks

Each sink implements one thing:

```
add_note(note) -> Receipt { url?, path?, id }   |   SinkError(retryable?)
```

where `note = { id (uuid), created_at, text, context{app, title, repo, branch, file, cwd}, audio_path?, format }`.
The uuid is the idempotency key: a retry must never duplicate a bullet.

**One sink at a time, switchable.** The default destination is a single
config setting (`sink = "markdown"`), overridable per note in the preview.
Simultaneous fan-out (writing the same note to two apps) is supported by the
router shape but off by default — duplicated notes mean two copies to keep in
sync and a preview that can't show you where it actually landed. The router
takes a list of sinks; config makes that list length one.

The router records the per-sink outcome in a small SQLite outbox
(`~/.local/state/pushnote/outbox.db`) and retries retryable failures with
backoff, so a sink that's down doesn't lose the note.

**Factory shape (deliberately small):** one `Protocol` for the contract, one
adapter class per sink, and a single registry/factory that turns config into
the active instance.

```python
class NoteSink(Protocol):
    name: str
    def add_note(self, note: Note) -> Receipt: ...

_SINKS: dict[str, type] = {}          # "notecraft" -> NoteCraftSink, ...

def register(name: str):
    def deco(cls): _SINKS[name] = cls; return cls
    return deco

def create_sink(cfg) -> NoteSink:
    # cfg.sink = "markdown"; per-sink block is [sinks.markdown]
    return _SINKS[cfg.sink](cfg.sinks[cfg.sink])
```

- The router and preview only ever see `NoteSink`; adding a note app is a new
  class + `@register("name")` + a config block — no router edits. Switching
  apps is a one-line config change.
- A plain registry dict, not a GoF AbstractFactory hierarchy, and no dynamic
  plugin loading (entry points / imports) until a third-party sink actually
  needs it. At a handful of adapters that would be ceremony.
- Tests use a `FakeSink` registered the same way; the outbox and retry logic get
  exercised without touching Notecraft or Anchor.
- Per-sink config stays in its own block (`[sinks.anchor]`, `[sinks.notecraft]`)
  and is passed to the constructor, so adapters don't read global config.
- If fan-out is ever wanted: `create_sink` becomes `create_sinks(cfg) -> list`
  and the router loops. No adapter changes.

### 7.1 Notecraft

Notecraft is "notes as plain files in plain folders": notebooks are folders of
sections and pages (`.cmgfm`/HTML with `_node.toml`), plus a CLI and an MCP
server. There are three possible integration paths:

1. **Control API (preferred).** Launch NoteCraft with `--control <port>`;
   `notecraft-cli` then drives the running app: `tree.read`, `search.query`,
   `node.create` (make today's page if missing), `page.load` + `page.save`
   (append the bullet to the body). Needs `NOTECRAFT_CONTROL_KEY` and the
   control port in config. `notecraft-cli mcp --connect <port>` exposes the
   same capabilities as an MCP server if we'd rather the daemon speak MCP.
2. **Write the notebook files directly.** Avoid — the format is structured
   (node ids, front matter, body format); hand-editing risks corrupting a
   notebook and duplicates what the control API already does.
3. **In-app dictation (`voice.*`)** — Notecraft's own capture flow. Out of
   scope for the daemon; it's the reason we don't need to build a Notecraft
   plugin.

Open question for build: does `notecraft` run with `--control` by default when
launched from the desktop entry, or does the autostart need a wrapper? Verify
before committing to path 1; if control mode is awkward, the markdown-folder
sink stays the default and Notecraft becomes opt-in.

Implementation note: the built sink shells out to `notecraft-cli` against the
notebooks folder. On Windows the NoteCraft app installs `notecraft-cli.exe` in
`C:\Program Files\NoteCraft` without adding it to `PATH`, so the CLI is resolved
at call time from `PATH` first and then from NoteCraft's default install folders
(see `resolve_notecraft_cli` in `sinks/notecraft.py`, reused by `doctor`).
`notecraft-cli` writes UTF-8, including em dashes/middle dots/ellipses in page
bodies, so its subprocess output is decoded as UTF-8 (`errors="replace"`) on
every OS — decoding with the Windows ANSI code page (cp1252) makes `page.load`
produce mojibake and `page.save` fail its `expected_body` check forever.

### 7.2 Anchor (self-hosted)

Anchor is a self-hosted Keep-style notes app (NestJS + Prisma + Postgres,
Next.js frontend) reached at a LAN address (default port 3240); tested against
release `0.18.1`. It has a real REST API — undocumented, but every route accepts a
per-user API token as `Authorization: Bearer <token>`. The token is 64 hex
chars, managed in Settings → API token, and has no scopes (full account), so
treat it as a secret and store it outside the config file.

**Write path (v0.18.1):**

- Notes are stored as a stringified Quill Delta (`content`), not markdown.
  A plain note is `{"ops":[{"insert":"text\n"}]}`.
- `POST /api/notes` with a **client-generated UUID as `id`** is idempotent — a
  retried create returns the existing note instead of duplicating. That's our
  outbox idempotency key for free.
- Appending to the day's note is read-modify-write: `GET /api/notes/:id`,
  parse `content`, append `{insert: "\n- 14:32 — ...\n"}`, then
  `PATCH /api/notes/:id` with `{content, baseVersion: note.version}`. On `409`
  the response carries `serverNote`; re-merge and retry. There is no append
  primitive, so the daily note is always rewritten whole.
- The note's web URL goes in the receipt so the toast can link to it.
- No MCP server in 0.18.1 (it's on `main`, unreleased, and accepts markdown —
  worth revisiting once a release ships). No webhooks, no filesystem folder.
  Don't write Postgres directly: it would bypass version bumps, note history,
  and the sync changelog.
- Gotcha: don't retry on `401`. A known bug makes repeated 401s from Anchor's
  auth/sync endpoints trigger fail2ban IP bans. A bad token should surface as
  "Anchor: token rejected" and stop, not loop.
- Anchor is the one sink that leaves the machine — LAN only, to the configured Anchor server.

Adapter plan: one `anchor` sink behind the same `add_note` interface. It finds
or creates today's `Voice notes — YYYY-MM-DD` note (remember the note id in
state to avoid a search each time), appends the bullet, and returns the note
URL. Optional later: tag captures `voice` so they're filterable.

## 8. Process and runtime layout

- **Language:** Python 3.12 via `uv` for the daemon and CLI. This isn't a web
  app — it's a local daemon plus a native overlay — and Python is the shortest
  path to the parts that matter: `faster-whisper` is Python-native,
  `parec`/`xprop`/`/proc` are subprocess calls, and the hotkey command is a
  thin CLI the KDE shortcut invokes. One package, `pushnote`, exposing the
  daemon and a CLI.
- **Overlay (built):** a separate Rust binary, `pushnote-overlay`, in
  `overlay/`, built with **Rune** (`github.com/anomalyco/rune`) pinned to rev
  `107fc17f9c30a9c16755b0625291b43628a47ee0` (toolchain pinned in
  `overlay/rust-toolchain.toml` — Rust 1.99.1; the old cargo rejects Rune's
  workspace manifest as a git dep). It's a dumb view spawned once per preview:
  the daemon writes one JSON object to its stdin (``text``, ``chips``,
  ``destination``, ``timeout_s``) and closes stdin; the binary shows a
  560×264 warm-charcoal card top-centre with the transcript preselected, the
  context chips, `→ <sink>`, key hints and Save/Discard buttons; it prints one
  JSON line on stdout — `{"action":"save","text":...}`,
  `{"action":"discard"}`, or `{"action":"rerecord"}` — hides and exits 0. The
  card owns the idle timeout (auto-saves current text) and resets on activity.
  `preview.mode` = `overlay` (fall back to kdialog if the binary is missing),
  `auto`, `kdialog`, or `none`. The release binary is installed at
  `~/.local/bin/pushnote-overlay`; `preview.overlay_bin` / env
  `PUSHNOTE_OVERLAY_BIN` overrides discovery.
- **Focus return:** the overlay doesn't restore the prior X11 window, so the
  daemon captures `_NET_ACTIVE_WINDOW` before spawning it and re-activates that
  window afterwards via an EWMH ClientMessage (`focus.py`, ctypes libX11,
  best-effort).
- **Toasts:** `notifier.popup` prefers `gdbus` → org.freedesktop.Notifications
  (kdialog's passive popup exits instantly on Plasma 5.27), then kdialog,
  then notify-send.
- **Windows:** no kdialog, so `preview.mode` is restricted to `overlay`,
  `auto`, or `none`; when the overlay binary is missing, preview falls back to
  save-as-is. Desktop notifications are log-only for now.
- **Rune caveats:** v0.0.1, months old, pre-release, not on crates.io —
  consumed by git rev, API moves under you, issues-only contribution model,
  docs site is private (source + README are the manual). Pin a rev and bump
  deliberately. If it gets in the way, the overlay is replaceable behind the
  stdin/stdout JSON contract — **egui** is the low-risk drop-in, PySide6 the
  fallback — without touching the daemon.
- **Other alternatives considered:** whole-app Rust (`whisper-rs`) — more build
  effort, STT bindings lag; C++/Qt — more ceremony than needed; Go — weak
  native GUI story and immature Whisper bindings.
- **Daemon:** `pushnote daemon` (systemd user service). Owns audio capture,
  STT model, context snapshot, router, outbox. Listens on
  `$XDG_RUNTIME_DIR/pushnote.sock`.
- **CLI:** `pushnote toggle` (what the KDE hotkey calls), `status`,
  `last`, `retry`, `cancel`, `sinks`. Tiny; the hotkey command must return
  instantly (fire-and-forget IPC to the daemon).
- **Hotkey:** KDE custom shortcut (System Settings → Shortcuts → Custom) bound
  to `pushnote toggle`. Avoids evdev/root and works across all apps on X11.
  Default suggestion: `Meta+Alt+N`. (Rune has global shortcuts too, but KDE's
  shortcut is simpler and keeps the overlay replaceable.)
- **Preview overlay:** frameless always-on-top window, centered near the top
  of the active screen; no focus stealing until shown, then it takes keyboard
  focus for editing and returns focus to the previous window on save/discard
  (remember the previously active X11 window id and re-activate it).
- **Config:** `~/.config/pushnote/config.toml` — audio source, STT model/
  device, context providers, preview timeout, hotkey note, per-sink blocks
  with secrets read from env/files, not inline.
- **Updates:** stdlib-only `updater.py` talks to GitHub Releases (latest
  release API, 6 s timeout, `pushnote/<version>` User-Agent). The daemon's
  background worker checks on start then every 24 h when
  `[updates] auto_check` is true, caching the result in memory; `status`
  carries `update` (`null` before the first check), and synchronous
  `update.check` / `update.install` IPC commands drive Settings. A newer tag
  only sets `has_update` once the platform's assets are in the release:
  `Pushnote-Setup-<version>.exe` + `SHA256SUMS-windows` for Windows, or
  `pushnote-linux-x86_64.tar.gz` + `pushnote_<version>_amd64.deb` +
  `SHA256SUMS` for Linux (asset names compare case-insensitively). The release
  workflow creates the GitHub release from the Linux job before the Windows job
  uploads, so a newer tag without this platform's files returns
  `has_update: false, pending: true`; the Updates pane says the release is
  still being published and `update.install` refuses with "release assets are
  not ready yet". Windows
  downloads `Pushnote-Setup-<version>.exe` to `%LOCALAPPDATA%\pushnote\updates`,
  verifies `SHA256SUMS-windows` when present, and spawns it detached with
  `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` after the IPC reply. Linux
  downloads the `.deb` (or tarball for a per-user install) into
  `~/Downloads/Pushnote`, verifies `SHA256SUMS` when present, and returns a
  command string instead of escalating privileges. No new dependencies:
  `urllib` + `subprocess`; installers are never run automatically on Linux.
- **State:** `~/.local/state/pushnote/` (outbox DB, last audio temp, logs),
  `$XDG_RUNTIME_DIR/pushnote/` (socket, in-flight wav).

## 9. Privacy and retention

- Audio is local, in memory/tmp, deleted after a successful save unless
  `keep_audio = true` (default off). Transcripts never leave the machine
  except to the Anchor sink on the LAN.
- No screen capture/OCR in v1.
- Context snapshot is shown in the preview before saving — nothing is attached
  invisibly.
- Logs record lengths and statuses, not transcript text.
- Update checks contact GitHub's Releases API for this repo (latest tag and
  assets) once a day or on demand; no identifiers are sent. Disable with
  `updates.auto_check = false` / `PUSHNOTE_DISABLE_UPDATE_CHECK=1`.

## 10. Failure modes worth designing for

| Case | Handling |
|---|---|
| Silent clip / mic muted | No speech detected → toast "nothing captured", discard, no preview. Manual stop keeps ≥0.3 s even below threshold |
| STT error / CUDA unavailable | Fall back to CPU model; keep wav; Retry in preview |
| Whisper mangles an identifier | Prompt bias + editable preview + per-repo glossary |
| Focus changed between press and preview | Context is snapshotted at press; preview shows what was attached |
| Sink down / Notecraft not in control mode | Outbox + backoff; toast says "queued"; optional fallback sink if configured |
| Daemon crash mid-recording | In-flight wav survives in runtime dir; offer recovery on next start (v2) |
| Hotkey pressed twice fast | Toggle debounce (ignore <300 ms) |
| Long note (meeting-length) | 5-minute cap; longer is out of scope |
| Preview forgotten | 30 s idle auto-save of the text as-is |

## 11. Build plan

- **M0 — spike (done):** capture from the headset with `pw-record`, transcribe
  with faster-whisper on CUDA, print text. Findings in §5 (pw-record not parec,
  quiet mic needs normalization, ~0.5 s transcription).
- **M1 — usable (done):** daemon + unix socket + KDE hotkey (`Meta+Alt+N` →
  `pushnote toggle`) + Rune preview overlay + markdown-folder sink + context
  snapshot (window title, terminal cwd, git repo/branch). Daily bullets work
  end-to-end from the hotkey; `~/.config/pushnote/config.toml` and a systemd
  user unit (`pushnote.service`) are installed on the dev desktop.
- **M2 — Notecraft sink:** find-or-create today's page in a `Daily` section
  via control API; verify control-mode launch.
- **M3 — Anchor sink + routing switch (done):** Anchor adapter (rolling
  `Voice notes — YYYY-MM-DD` note, `voice` tag, Quill Delta append with
  `baseVersion` conflict retry, single-shot 401 fail-fast), SQLite outbox with
  exponential backoff + `pushnote retry`, async outbox worker, and the overlay
  destination picker (click the `→ Notecraft ⌄` pill or `Ctrl+D` to cycle
  Notecraft → Anchor → Markdown for one note; the chosen sink is what the
  outbox records). Markdown sink got an invisible `pushnote:id` marker for
  retry idempotency. Default sink is `markdown`; Notecraft and Anchor are
  opt-in via Settings → Add notes app.
- **M4 — polish (done):** `pushnote-tray` (second Rune binary, systemd user
  unit) with StatusNotifierItem tray (status, Settings…, Retry queued notes,
  Quit), a full-config Settings window driven by `config.get`/`config.set`
  (default notes app, enabled sinks + per-sink fields, audio, STT, preview,
  outbox), and a persistent non-activating recording pill overlay while the
  daemon is recording. `enabled_sinks` controls which sinks appear in the
  preview destination picker. README, packaging units and public-release
  defaults (Anchor default URL `http://localhost:3240`). Notes-apps pane became
  dynamic: sink types + instances, Add notes app chooser, remove/default,
  schema-driven fields; built-in Command/Webhook sink types and Python sink
  plugins (`docs/plugins.md`, `examples/plugins/`); config schema v2 with
  migration. Brand mark (note tile + amber voice bars / recording dot) used for
  app icon, window/taskbar icon, and tray icon (idle/recording variants);
  icons + desktop entry in `overlay/packaging/`.
- **M4 — polish:** prompt-bias glossary, silence auto-stop, start/stop sounds,
  tray indicator, systemd unit, `last`/`retry` CLI.

## 12. Patterns and where they sit

Not a pattern catalogue — these are the ones doing actual work in this design.

| Pattern | Where | Why it's there |
|---|---|---|
| State machine | Daemon lifecycle (`idle → recording → transcribing → reviewing → saving`) | One place decides what a hotkey press, silence timeout, save, or cancel means in every state. Prevents "hotkey while transcribing" bugs. |
| Observer / event bus | State machine emits events; recording indicator, preview overlay, tray, and toasts subscribe | UI listens to state; it never calls into audio or STT directly. |
| Strategy | Context providers (`window`, `terminal`, `git`, `editor`) and STT engines (CUDA / CPU fallback) | Each is a small interface picked by config or runtime; context providers can be added/removed without touching the snapshot builder. |
| Pipeline (chain) | Context snapshot: providers run in order, each enriches the snapshot and may contribute nothing; formatter renders `Note → bullet` before the sink | Failures degrade gracefully; a note is never blocked on one provider. |
| Adapter + registry/factory | `NoteSink` implementations (§7) | Wraps Notecraft's control API and Anchor's REST/Delta behind one contract; config picks the active one. |
| Facade | Daemon's unix socket + CLI (`toggle`, `status`, `retry`, `last`) | The hotkey command is fire-and-forget; the CLI hides the state machine, audio, STT, and overlay behind a few verbs. |
| Command | CLI verbs and preview actions (save, discard, re-record) become commands on the daemon | Hotkey, overlay buttons, and CLI are the same operations; one code path per action. |
| Transactional outbox + idempotent delivery | SQLite outbox, note UUID as idempotency key, retry with backoff | A sink outage or daemon restart can't lose or duplicate a note. Non-retryable errors (Anchor 401) fail fast instead of looping. |
| Producer/consumer, bounded | Audio capture thread → single transcription worker → preview | One capture at a time; a second hotkey press stops the first rather than starting a second worker. |
| Constructor injection | Config blocks passed to sink/provider/engine constructors | No globals; tests register a `FakeSink` and exercise the outbox without real apps. |

Deliberately not used: event sourcing, a DI container, plugin discovery,
pub-sub libraries, GoF `AbstractFactory`/`Observer` class hierarchies. At this
size they'd be structure without a problem to solve.

## 13. Resolved decisions

1. **Default sink:** Markdown folder. A fresh install writes one markdown
   sink; Notecraft and Anchor are added later with Settings → Add notes app.
   The preview can still override per note; this just decides where Enter
   sends it.
2. **Notecraft layout:** a `Daily` section with one page per day (title
   `YYYY-MM-DD`), created on the first note of the day. Not a single Inbox.
3. **Anchor shape:** one rolling `Voice notes — YYYY-MM-DD` note per day, with
   captures tagged `voice` so they're filterable.
4. **Audio retention:** delete the recording after a successful save
   (`keep_audio = false`). No opt-in keep flag for v1.
5. **Hotkey:** `Meta+Alt+N`, configurable through the KDE custom shortcut
   (the shortcut is a KDE setting, not stored in pushnote's config; the CLI
   verb it calls is `pushnote toggle`).

Still to verify during build (not a product decision): whether `notecraft`
launches with `--control <port>` from the desktop entry or needs an autostart
wrapper (§7.1).
