# pushnote-overlay

The preview card pushnote's daemon spawns once per voice note. A frameless, always-on-top
Rune overlay near the top-center of the primary display: you check the transcript, fix it if
needed, and tell the daemon what to do. It is a dumb view — it holds no state of its own.

## Protocol

**stdin** — one JSON object, read to EOF (close stdin after writing it):

```json
{
  "text": "Check the reconnect backoff in the proxy client.",
  "chips": ["repo `pushnote`", "branch `main`", "app `Code`"],
  "destination": "Notecraft",
  "timeout_s": 30
}
```

- `text` — the transcript. Preselected on open, so typing replaces it.
- `chips` — context pills; may be empty or missing. `key \`value\`` and `key value` both render
  as a key + value pill; anything else shows as plain text.
- `destination` — short label shown as `→ Notecraft`; empty or missing hides it.
- `timeout_s` — idle seconds before the card saves by itself. Missing → 30. `0` or negative
  disables the auto-save. The countdown restarts on every key, edit, or click inside the card.
- Unknown keys are ignored. Wrong types or malformed JSON → exit 2 with a message on stderr.

**stdout** — exactly one JSON line, then the card hides and the process exits 0:

```json
{"action":"save","text":"<final edited text>"}
{"action":"discard"}
{"action":"rerecord"}
```

Nothing else is ever written to stdout. Rune's own diagnostics go to stderr.

## Interaction

| Input | Result |
|---|---|
| `Enter` | `save` with the edited text; an empty or blank field is `discard` |
| `Esc` | `discard` |
| `Ctrl+R` | `rerecord` |
| `Shift+Enter` | newline in the transcript (Enter still saves) |
| **Discard** / **Save** buttons | same as `Esc` / `Enter` |
| clicks on the card's blank areas | keep the transcript focused |

The transcript wraps over three lines and scrolls beyond that, keeping the caret in view.
Chips wrap onto a second row; longer ones are elided rather than overflowing.
A 30 s idle auto-save works like `Enter` (current text, or `discard` when empty).

## Build

```sh
cargo build          # -> target/debug/pushnote-overlay
```

`rust-toolchain.toml` pins Rust 1.99.1, the channel Rune itself develops on. Cargo 1.97.1
(this machine's previous default) refuses to load Rune's manifests as a git dependency
("`default-features = false` cannot override workspace's `default-features`"), so build with
the pinned toolchain — plain `cargo build` in this folder picks it up.

The Rune git rev is pinned in `Cargo.toml` and in `Cargo.lock`. A warm dependency cache
lives in `/tmp/rune-target`; `CARGO_TARGET_DIR=/tmp/rune-target cargo build` reuses it.

## Headless checks

Debug builds include Rune's tooling CLI. The overlay is the `pushnote-overlay` window:

```sh
# render the card without a display server (PNG is 2x: 1224x644 for the 612x322 window)
./target/debug/pushnote-overlay --window pushnote-overlay --snap /tmp/overlay.png < sample.json

# drive keys and read the answer on stdout
printf '[{"t":0.1,"type":"key","name":"Enter"}]' > enter.json
./target/debug/pushnote-overlay --window pushnote-overlay --script enter.json < sample.json
# {"action":"save","text":"..."}

printf '[{"t":0.1,"type":"key","name":"r","cmd":true}]'  # Ctrl+R -> rerecord
printf '[{"t":0.1,"type":"key","name":"Escape"}]'        # Esc    -> discard
printf '[{"t":0.1,"type":"type","text":"replaced"},{"t":0.4,"type":"key","name":"Enter"}]'
printf '[{"t":0.1,"type":"tap","key":"save"}]'           # click Save / "discard"
```

With a terminal on stdin, or with no piped payload and a tooling flag, a built-in demo note
is shown so `--snap` works with nothing attached. A piped but empty stdin without flags is an
error (exit 2).

The headless runner fast-forwards idle gaps without polling, so the idle auto-save only shows
up there with a short `timeout_s` (around 0.1 s). In the real window it fires on time.

## Notes for the daemon

- Write the JSON, close stdin, and read stdout until the process exits — one line is the
  whole answer. The overlay exits on its own, including at the idle timeout, so a daemon-side
  kill timer is only a backstop.
- Do not pass arguments; arguments mean "tooling CLI".
- The overlay takes X keyboard focus when it shows and does not restore the previous window
  afterwards — that stays the daemon's job.
- On X11 Rune may log `transparency unavailable ... drawing it opaque` to stderr on startup;
  on the target desktop (KWin, compositing on) the card still renders with rounded corners and
  a drop shadow, as verified in a live session.
- `pushnote-overlay` is built for the Rune rev in `Cargo.toml`; bump the rev deliberately and
  re-run the headless checks above.
