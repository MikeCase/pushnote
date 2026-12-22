# Writing a Pushnote sink plugin

A **sink** is where a captured note is delivered. Pushnote ships five types
(`markdown`, `notecraft`, `anchor`, `command`, `webhook`), and a plugin can add
more: drop a Python file in `~/.config/pushnote/plugins/` that registers a sink
**type**, and Pushnote does the rest — the Settings window renders its fields
and offers it under **Add notes app** automatically, the daemon validates and
saves its config, the outbox retries failures, and the overlay destination
picker can route notes to it.

A plugin runs inside the Pushnote daemon process with your user's privileges.
There is no sandbox: only install plugins you trust.

- [How plugins are discovered](#how-plugins-are-discovered)
- [The sink contract](#the-sink-contract)
- [Registering a type and its fields](#registering-a-type-and-its-fields)
- [Field schema reference](#field-schema-reference)
- [Delivery, retries and idempotency](#delivery-retries-and-idempotency)
- [Secrets, logging and privacy](#secrets-logging-and-privacy)
- [Dependencies and packaging](#dependencies-and-packaging)
- [Testing your plugin](#testing-your-plugin)
- [Full example](#full-example)
- [Troubleshooting](#troubleshooting)

## How plugins are discovered

- Directory: `~/.config/pushnote/plugins/` (more precisely
  `$XDG_CONFIG_HOME/pushnote/plugins`), or the directory named by
  `PUSHNOTE_PLUGINS_DIR`.
- Every top-level `*.py` file not starting with `_` is loaded. Subdirectories
  are ignored; helper modules can live next to the plugin (see
  [Dependencies and packaging](#dependencies-and-packaging)).
- Loading imports the module once per daemon process; the `@register(...)`
  decorator at module level is what makes the type available. A broken plugin
  is logged and skipped — it never stops the daemon.
- Plugin scanning happens at daemon start and lazily whenever sink types are
  listed (`config.get`, `pushnote sinks`, `pushnote doctor`, `create_sink`).
  **After adding or editing a plugin file, restart the daemon** so the new
  code is imported: `systemctl --user restart pushnote`. (The tray's Settings
  window reloads its type list every time it opens, so a newly registered type
  shows up in **Add notes app** without restarting the tray.)

## The sink contract

A sink is a class with two members:

```python
class MySink:
    name = "my_type"                 # the type id (not the instance id)

    def __init__(self, endpoint="", timeout_s=10.0, **kw):
        ...                          # field values arrive as keyword arguments

    def add_note(self, note) -> Receipt:
        ...                          # do the work; return a Receipt or raise SinkError
```

### `note`

`note` is a `pushnote.note.Note` dataclass:

| Attribute | Type | Meaning |
|---|---|---|
| `id` | `str` | UUID4, generated once per capture. **Stable across retries** — use it as your idempotency key. |
| `created_at` | `datetime` | Local timezone-aware timestamp of the capture. |
| `text` | `str` | The final (possibly user-edited) transcript. May contain newlines. |
| `context` | `Context` | Snapshot taken at hotkey press (all fields are `str`, possibly empty): `timestamp`, `hostname`, `app`, `title`, `repo`, `branch`, `file`, `cwd`. |

Helpers available in the daemon environment:

```python
from pushnote.formatter import render_bullet
bullet = render_bullet(note)          # the standard markdown bullet, trailing "\n"

from pushnote.sinks.payload import note_payload
payload = note_payload(note)          # dict: id, created_at, text, context{}, bullet, source
```

`render_bullet(note)` produces:

```markdown
- 14:32 — Check the reconnect backoff in the proxy client.
  `pushnote` · repo `pushnote` · branch `main` · file `client.py` · app `Code`
```

### `Receipt`

Return a `Receipt` on success:

```python
from pushnote.sinks import Receipt

Receipt(
    id=note.id,            # or your target's id (e.g. an Anchor note id); required
    path="/path/to/file",  # optional: shown in the "saved → …" toast
    url="https://…",       # optional: shown in the toast instead of path
)
```

### `SinkError`

Raise `SinkError(message, retryable=True)` when the note cannot be delivered:

```python
from pushnote.sinks import SinkError

raise SinkError("my_app: server returned 503", retryable=True)
raise SinkError("my_app: token rejected", retryable=False)
```

- **`retryable=True`** (default): the outbox keeps the note and retries with
  backoff (`5, 15, 60, 300, 900, 3600` s by default, configurable). Use it for
  transient conditions: network errors, timeouts, 5xx, rate limits, a target
  app being closed.
- **`retryable=False`**: the note is marked failed and not retried until the
  user runs **Retry queued notes** (`pushnote retry`). Use it for permanent
  conditions: bad credentials, rejected input, a missing executable.
- A missing/invalid configuration detected in `__init__` should raise
  `SinkError(..., retryable=False)`; the outbox marks that attempt failed
  without touching the note.
- Any other exception escaping `add_note` is logged and treated as
  **retryable**, so an accidental bug doesn't silently drop a note — but it
  will retry on every backoff step, so raising `SinkError` with the right
  `retryable` value is better.
- The failure message is shown in a desktop toast and written to the log, so
  keep it short and secret-free.

Router caching: one sink instance is created per configured instance id and
reused for deliveries until configuration changes (`config.set` clears the
cache). Keep `__init__` cheap and side-effect-free; do lazy setup in
`add_note`. Deliveries run one at a time on the daemon's outbox worker thread.
Bound any network call with a timeout (use the configured `timeout_s` field).

## Registering a type and its fields

```python
from pushnote.sinks import register, Receipt, SinkError

@register(
    "my_type",                           # type id: lowercase, unique, not a built-in name
    label="My Notes App",                # shown in Settings and the type chooser
    description="One line explaining where notes go.",
    fields=[
        {
            "key": "endpoint",           # constructor keyword name
            "label": "Endpoint",         # Settings form label
            "type": "text",              # text | number | bool | choice
            "default": "https://example.com/hook",
            "required": True,
            "hint": "Shown under the field in Settings.",
        },
        # ...
    ],
)
class MyTypeSink:
    name = "my_type"

    def __init__(self, endpoint="", timeout_s=10.0, **kw):
        self.endpoint = str(endpoint)
        self.timeout_s = float(timeout_s)

    def add_note(self, note) -> Receipt:
        ...
```

Notes:

- The **type id** (`"my_type"`) is global and appears in the config as
  `type = "my_type"`. The **instance id** is the config table key
  (`[sinks.my-private-notes]`) and is chosen when the user adds an app in
  Settings. Users can add several instances of your type with different
  fields — don't hardcode paths or endpoints, always use the constructor
  arguments.
- `register` is a decorator on the class. `label` defaults to the id with
  words title-cased; `description` defaults to empty; `fields` defaults to
  none (a fieldless type works, e.g. for a sink that always writes to a fixed
  place).
- `name` on the class should match the type id (it is part of the `NoteSink`
  protocol but routing uses the registry id).
- Don't call `@register` with one of the built-in ids (`markdown`, `notecraft`,
  `anchor`, `command`, `webhook`); overwriting a built-in is possible but will
  confuse users.
- Field values are validated and coerced before your constructor is called:
  `text` → `str`, `number` → `float`, `bool` → `bool`, `choice` → `str`
  (one of the option values). Always accept `**kw` so future fields don't
  break your constructor.

## Field schema reference

Each entry of `fields` is a dict:

| Key | Required | Meaning |
|---|---|---|
| `key` | yes | Constructor keyword and config key. Must be a valid identifier; unique within the type. |
| `label` | recommended | Name shown in Settings. Falls back to the key if omitted. |
| `type` | no | `"text"` (default), `"number"`, `"bool"`, or `"choice"`. |
| `default` | no | Pre-filled value when a new instance is created. Defaults: `""`, `0`, `False`, `""` for choice. |
| `required` | no | Default `false`. If `true`, Settings and `config.set` reject an empty value. |
| `hint` | no | Small helper text under/next to the field in Settings. |
| `options` | for `choice` | `[{"value": "...", "label": "..."}]`. `value` **must be a string** (empty string is allowed); `label` is display-only. |

How each type behaves:

- **`text`** — single-line string input. Paths are passed through verbatim (do
  `Path(value).expanduser()` yourself if you accept `~`; this is what the
  built-in sinks do).
- **`number`** — numeric input; validated as a number by Settings and
  `config.set`, delivered as `float`.
- **`bool`** — switch in Settings; delivered as `bool`.
- **`choice`** — option pills in Settings; the stored value must be one of the
  option values, delivered as `str`.

The schema also drives `pushnote config get` → `meta.sink_types`, where every
type appears with its id, label, description and fields. The Settings window
uses exactly that list to render the "Add notes app" chooser and each instance
card, so you never need to write UI code.

## Delivery, retries and idempotency

Pushnote has **at-least-once** delivery: a note is written to the SQLite outbox
before the sink is called, and a retryable failure (or a crash between your
side effect and the outbox commit) can call `add_note` again with the **same
`note.id`** and the same text/context. Your sink should therefore be idempotent
on `note.id`:

- Fastest option where the target allows it: upsert or client-assigned ids
  (Anchor uses the capture id for creates; Notecraft appends a hidden
  `<!-- pushnote:id:<uuid> -->` marker and skips if present; Markdown does the
  same check).
- If your backend can search, look for the id or exact bullet text before
  appending.
- For append-only files or cards where an occasional duplicate on a crashed
  attempt is unacceptable, embed an invisible id (HTML comment, property, tag)
  and check for it.

Also remember:

- `created_at` is the capture time, not delivery time — use it (not `now()`) for
  the bullet's timestamp and daily-note key so a retried note lands in the
  right day.
- The outbox retries `retryable=True` failures with backoff indefinitely
  (capped at 1 hour by default). For something permanently broken, raise
  `retryable=False` so the user can fix it and press **Retry queued notes**.
- Each delivery runs on the outbox worker thread with no other deliveries in
  parallel; blocking briefly is fine, hanging is not — pass a timeout to
  every network/subprocess call.

## Secrets, logging and privacy

- Configuration lives in `~/.config/pushnote/config.toml` (mode 0600). Fields
  of type `text` are visible in plain text in the Settings window and that
  file; for API tokens, follow the built-in Anchor approach: store a **token
  file path** as the field and read the secret from that file (mode 0600,
  `~/.config/pushnote/<app>.token`) inside `add_note`.
- The daemon's log is `~/.local/state/pushnote/pushnote.log` (plus journald).
  Never log `note.text`, excerpts of `note.context` beyond non-sensitive IDs,
  tokens, headers, or full request/response bodies. Log lengths, status codes
  and short, secret-free messages.
- Error messages returned in `SinkError(message)` are shown in desktop
  notifications and written to the log — keep them short and secret-free.
- Audio never reaches a sink; only the transcript, context snapshot, timestamps
  and note id do. Sending them anywhere is entirely your plugin's choice.
- Use `logging.getLogger("pushnote.sinks.<yourtype>")` for diagnostics; it
  inherits the daemon's handlers and level.

## Dependencies and packaging

- A plugin runs in Pushnote's Python environment (the repo `.venv` in a source
  install). Keep plugins **stdlib-only** when possible — it's the easiest way
  for others to install them.
- To use a third-party package: `uv pip install --python <the pushnote venv>/bin/python <package>`
  (e.g. `gkeepapi` for Google Keep) and document that requirement in the
  plugin's docstring. There is no separate plugin dependency manager yet.
- A plugin may be a single file, or a file plus helper modules in the same
  folder. The plugins directory is not automatically on `sys.path`; if you
  want sibling imports, add it yourself at the top of your plugin:
  ```python
  import sys
  from pathlib import Path
  sys.path.insert(0, str(Path(__file__).resolve().parent))
  ```
  (or keep everything in one file).
- Distribution: share the `.py` file with installation instructions ("copy to
  `~/.config/pushnote/plugins/myapp.py`, restart the daemon, open Settings →
  Notes apps → Add notes app → My App"). A future version may add
  entry-point packages; the file-drop API here is the supported v1 contract.
- The plugin API is the names exported from `pushnote.sinks`:
  `register`, `Receipt`, `SinkError`, `NoteSink`. Treat everything else under
  `pushnote.*` as internal (though `pushnote.formatter.render_bullet` and
  `pushnote.sinks.payload.note_payload` are safe, documented helpers).

## Testing your plugin

Quick loop while developing:

```sh
# 1. Copy/link the plugin into the plugins folder and restart the daemon
install -Dm644 myapp.py ~/.config/pushnote/plugins/myapp.py
systemctl --user restart pushnote

# 2. Confirm the type loaded
pushnote doctor            # lists plugins dir + loaded plugin type(s)
pushnote config get        # meta.sink_types now includes "my_type" with fields
pushnote sinks             # available types includes "my_type"

# 3. Add an instance from the tray (Settings -> Notes apps -> Add notes app)
#    or via config.set / pushnote config set, then take a test note.
#    Check delivery/retry state:
pushnote status            # outbox: N pending, M failed
tail -f ~/.local/state/pushnote/pushnote.log
```

You can also exercise the sink directly without the daemon or microphone:

```python
import sys
sys.path.insert(0, "/path/to/pushnote/src")      # the repo's src/ (already on path in its .venv)
from datetime import datetime
from pushnote.note import Note
from pushnote.context import Context
from pushnote.sinks import create_sink, SinkError
from pushnote.config import load_config

cfg = load_config()
sink = create_sink(cfg, "my-instance-id")        # uses type + fields from config
note = Note(text="Check the backoff", context=Context(app="Code", repo="pushnote", branch="main"))
print(sink.add_note(note))
```

To force failure handling, temporarily point a field at a wrong path/URL and
check the log/outbox: retryable failures show as pending and retry with
backoff; non-retryable ones stay under `failed` until `pushnote retry`.

## Full example

A complete, working plugin is in the repository at
[`examples/plugins/example_sink.py`](../examples/plugins/example_sink.py) — it
registers a `file_append` type with two text fields and appends each rendered
bullet to a file. Copy it to `~/.config/pushnote/plugins/`, restart the
daemon, and it appears in **Add notes app** as **Append to file**.

A richer sketch showing all four field types, a token file, `urllib`,
idempotency and error classification:

```python
"""myapp sink: POST notes to https://myapp.example/api/notes"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from pathlib import Path

from pushnote.sinks import Receipt, SinkError, register

log = logging.getLogger("pushnote.sinks.myapp")


@register(
    "myapp",
    label="My App",
    description="Send notes to My App's HTTP API.",
    fields=[
        {"key": "base_url", "label": "Server URL", "type": "text",
         "default": "https://myapp.example", "required": True},
        {"key": "token_file", "label": "Token file", "type": "text",
         "default": "~/.config/pushnote/myapp.token", "required": True},
        {"key": "list_name", "label": "List", "type": "choice", "default": "inbox",
         "options": [{"value": "inbox", "label": "Inbox"},
                     {"value": "voice", "label": "Voice notes"}]},
        {"key": "tag", "label": "Tag each note", "type": "bool", "default": True},
        {"key": "timeout_s", "label": "Timeout (s)", "type": "number",
         "default": 10, "required": False},
    ],
)
class MyAppSink:
    name = "myapp"

    def __init__(self, base_url="", token_file="", list_name="inbox",
                 tag=True, timeout_s=10.0, **kw):
        self.base_url = str(base_url).rstrip("/")
        self.token_file = Path(str(token_file)).expanduser()
        self.list_name = str(list_name)
        self.tag = bool(tag)
        self.timeout_s = float(timeout_s)

    def _token(self) -> str:
        try:
            return self.token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SinkError(f"myapp: cannot read token file: {exc}", retryable=False) from exc

    def add_note(self, note) -> Receipt:
        payload = {
            "id": note.id,                       # stable across retries
            "list": self.list_name,
            "created_at": note.created_at.isoformat(),
            "text": note.text,
            "context": {
                "app": note.context.app, "repo": note.context.repo,
                "branch": note.context.branch, "file": note.context.file,
            },
            "tags": ["voice"] if self.tag else [],
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/notes",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token()}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                body = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise SinkError(f"myapp: token rejected ({exc.code})", retryable=False) from exc
            if exc.code in (408, 429) or exc.code >= 500:
                raise SinkError(f"myapp: server error {exc.code}", retryable=True) from exc
            raise SinkError(f"myapp: request rejected ({exc.code})", retryable=False) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SinkError(f"myapp: unreachable: {type(exc).__name__}", retryable=True) from exc

        try:
            created = json.loads(body or b"{}")
        except ValueError:
            created = {}
        log.info("delivered note to myapp (status=%s)", status)
        return Receipt(id=str(created.get("id") or note.id),
                       url=created.get("url"))
```

## Troubleshooting

- **Type doesn't appear in Settings / `pushnote config get`:** check the file
  is in `~/.config/pushnote/plugins/` (or `$PUSHNOTE_PLUGINS_DIR`), ends in
  `.py`, doesn't start with `_`, and the daemon was restarted. Run
  `pushnote doctor` and grep `~/.local/state/pushnote/pushnote.log` for
  `failed to load sink plugin …` — an import error in your module shows up
  there. Reopen the Settings window to refetch `config.get`.
- **Note marked queued / retrying forever:** your `add_note` is raising a
  retryable error (or a plain exception). Check the toast/log message; fix, or
  raise `SinkError(..., retryable=False)` for permanent failures.
- **Note fails immediately (`failed` in `pushnote status`):** a
  `retryable=False` error or a constructor config error — fix the config or
  script, then `pushnote retry`.
- **"unknown sink type" or "unknown sink instance" on delivery:** the instance
  was removed/renamed after the note was queued, or the plugin isn't loaded in
  the daemon process.
- **Config validation rejects a field:** `config.set` errors look like
  `sinks.<instance>.<field>: message` — check required/choice/number rules
  against your `fields` schema.
- **Import works in a test but not in the daemon:** the daemon runs from its
  own `.venv`; third-party packages must be installed into that environment
  (see [Dependencies and packaging](#dependencies-and-packaging)).
