#!/usr/bin/env bash
# Pushnote per-user installer / uninstaller.
#
# Works from a local checkout (./scripts/install.sh) or standalone:
#   curl -fsSL https://raw.githubusercontent.com/<repo>/main/scripts/install.sh | bash
#
# The standalone path downloads the latest GitHub Release asset
# pushnote-linux-x86_64.tar.gz.  TODO: replace DEFAULT_REPO with the real
# GitHub org/repo before public release (same placeholder as the website).
#
# Syntax stays POSIX-sh compatible so `curl ... | sh` also works; pipefail is
# enabled when running under bash.
set -eu
if [ -n "${BASH_VERSION:-}" ]; then
    set -o pipefail
fi

DEFAULT_REPO="your-org/pushnote" # TODO: replace with the real GitHub repo
ASSET_NAME="pushnote-linux-x86_64.tar.gz"
MIN_PYTHON="3.12"

usage() {
    cat <<'EOF'
Usage: install.sh [options]

  (no options)       install or upgrade Pushnote for the current user
  --update           reinstall/upgrade, preserving config, state and audio
  --uninstall        stop/disable services and remove installed files;
                     keeps config, state and kept audio
  --purge            with --uninstall, also remove config, state and kept audio
                     (never notes folders)
  --no-systemd       skip systemctl (install units/enable skipped)
  --from-archive PATH  install from a local release tarball (or http(s) URL)
  --prebuilt-dir DIR   directory containing pushnote-overlay and pushnote-tray
                       (or set PUSHNOTE_PREBUILT_DIR)
  -h, --help         show this help

Environment: HOME, XDG_DATA_HOME, XDG_CONFIG_HOME, XDG_STATE_HOME,
             PUSHNOTE_REPO (release repo for standalone installs),
             PUSHNOTE_PREBUILT_DIR, PUSHNOTE_BIN_DIR.
EOF
}

die() {
    echo "install.sh: error: $*" >&2
    exit 1
}

say() {
    echo "==> $*"
}

MODE="install"
UPDATE=0
NO_SYSTEMD=0
PURGE=0
FROM_ARCHIVE=""
PREBUILT_DIR="${PUSHNOTE_PREBUILT_DIR:-}"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --update) UPDATE=1 ;;
        --uninstall) MODE="uninstall" ;;
        --purge) PURGE=1; MODE="uninstall" ;;
        --no-systemd) NO_SYSTEMD=1 ;;
        --from-archive)
            [ "$#" -ge 2 ] || die "--from-archive needs a path or URL"
            FROM_ARCHIVE="$2"
            shift
            ;;
        --from-archive=*) FROM_ARCHIVE="${1#*=}" ;;
        --prebuilt-dir)
            [ "$#" -ge 2 ] || die "--prebuilt-dir needs a directory"
            PREBUILT_DIR="$2"
            shift
            ;;
        --prebuilt-dir=*) PREBUILT_DIR="${1#*=}" ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

if [ "$(id -u)" -eq 0 ]; then
    die "do not run as root; Pushnote installs per-user into your home directory"
fi
[ -n "${HOME:-}" ] || die "HOME is not set"
REPO="${PUSHNOTE_REPO:-$DEFAULT_REPO}"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN_DIR="${PUSHNOTE_BIN_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"
APP_DATA="$DATA_HOME/pushnote"
VENV="$APP_DATA/venv"
AUDIO_DIR="${PUSHNOTE_KEEP_DIR:-$HOME/.local/share/pushnote/audio}"
CONFIG_DIR="$CONFIG_HOME/pushnote"
STATE_DIR="$STATE_HOME/pushnote"
ICONS_ROOT="$DATA_HOME/icons"
ICON_TARGET="$ICONS_ROOT/hicolor"
APPS_DIR="$DATA_HOME/applications"
UNITS_DIR="$CONFIG_HOME/systemd/user"

TMP_DIRS=""
cleanup() {
    if [ -n "$TMP_DIRS" ]; then
        for d in $TMP_DIRS; do
            [ -n "$d" ] && rm -rf "$d"
        done
    fi
}
trap cleanup EXIT HUP INT TERM

new_tmp() {
    d=$(mktemp -d "${TMPDIR:-/tmp}/pushnote-install.XXXXXX")
    TMP_DIRS="$TMP_DIRS $d"
    printf '%s' "$d"
}

# ---------------------------------------------------------------------------
# repo / archive discovery
# ---------------------------------------------------------------------------

SCRIPT_DIR=""
if [ -f "$0" ]; then
    SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
fi
REPO_ROOT="${PUSHNOTE_REPO_ROOT:-}"
if [ -z "$REPO_ROOT" ] && [ -n "$SCRIPT_DIR" ]; then
    candidate=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
    if [ -f "$candidate/pyproject.toml" ] && [ -d "$candidate/src/pushnote" ]; then
        REPO_ROOT="$candidate"
    fi
fi

refresh_caches() {
    if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d "$ICON_TARGET" ]; then
        gtk-update-icon-cache -f -t "$ICON_TARGET" >/dev/null 2>&1 || true
    fi
    if command -v kbuildsycoca5 >/dev/null 2>&1; then
        kbuildsycoca5 --noincremental >/dev/null 2>&1 || true
    fi
    if command -v update-desktop-database >/dev/null 2>&1 && [ -d "$APPS_DIR" ]; then
        update-desktop-database -q "$APPS_DIR" >/dev/null 2>&1 || true
    fi
}

systemd_usable() {
    [ "$NO_SYSTEMD" -eq 0 ] && command -v systemctl >/dev/null 2>&1 \
        && systemctl --user show-environment >/dev/null 2>&1
}

# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------

uninstall() {
    say "uninstalling Pushnote for $HOME"
    if systemd_usable; then
        systemctl --user disable --now pushnote-tray.service pushnote.service \
            >/dev/null 2>&1 || true
        systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    rm -f "$BIN_DIR/pushnote" "$BIN_DIR/pushnote-overlay" "$BIN_DIR/pushnote-tray"
    rm -f "$APPS_DIR/pushnote.desktop"
    rm -f "$UNITS_DIR/pushnote.service" "$UNITS_DIR/pushnote-tray.service"
    if [ -d "$ICON_TARGET" ]; then
        find "$ICON_TARGET" -type f \( \
            -name 'pushnote.svg' -o \
            -name 'pushnote-tray.svg' -o \
            -name 'pushnote-tray-recording.svg' \
        \) -delete 2>/dev/null || true
    fi
    refresh_caches
    if [ "$PURGE" -eq 1 ]; then
        rm -rf "$APP_DATA" "$CONFIG_DIR" "$STATE_DIR" "$AUDIO_DIR"
        say "removed app data, config, state and kept audio (notes folders untouched)"
    else
        rm -rf "$VENV"
        rmdir "$APP_DATA" 2>/dev/null || true
        say "removed binaries, units, desktop entry, icons and venv"
        say "kept: $CONFIG_DIR, $STATE_DIR, $AUDIO_DIR"
    fi
    say "uninstall complete"
}

if [ "$MODE" = "uninstall" ]; then
    uninstall
    exit 0
fi

if [ "$UPDATE" -eq 1 ]; then
    say "updating Pushnote (config, state and kept audio are preserved)"
fi

# ---------------------------------------------------------------------------
# acquire assets
# ---------------------------------------------------------------------------

extract_archive() {
    archive="$1"
    dest="$2"
    mkdir -p "$dest"
    case "$archive" in
        http://*|https://*)
            command -v curl >/dev/null 2>&1 || die "curl is required to download an archive"
            curl -fsSL --retry 2 "$archive" -o "$dest/asset.tar.gz" \
                || die "could not download $archive"
            file="$dest/asset.tar.gz"
            ;;
        *)
            [ -f "$archive" ] || die "archive not found: $archive"
            file="$archive"
            ;;
    esac
    tar -xzf "$file" -C "$dest" || die "could not extract $archive"
    if [ ! -d "$dest/bin" ]; then
        sub=""
        for entry in "$dest"/*; do
            if [ -d "$entry" ] && [ -d "$entry/bin" ]; then
                sub="$entry"
                break
            fi
        done
        if [ -n "$sub" ]; then
            # SHA256SUMS sits beside the top-level dir in that layout.
            if [ -f "$dest/SHA256SUMS" ]; then
                ( cd "$dest" && sha256sum -c SHA256SUMS ) >&2 \
                    || die "checksum verification failed"
            fi
            printf '%s' "$sub"
            return 0
        fi
    fi
    if [ -f "$dest/SHA256SUMS" ]; then
        echo "==> verifying SHA256SUMS" >&2
        ( cd "$dest" && sha256sum -c SHA256SUMS ) >&2 \
            || die "checksum verification failed"
    else
        echo "note: SHA256SUMS not present in archive; skipping checksum check" >&2
    fi
    printf '%s' "$dest"
}

ASSET_DIR=""
ARCHIVE_ROOT=""
if [ -n "$FROM_ARCHIVE" ]; then
    tmp=$(new_tmp)
    ARCHIVE_ROOT=$(extract_archive "$FROM_ARCHIVE" "$tmp/extract")
    ASSET_DIR="$ARCHIVE_ROOT"
elif [ -z "$REPO_ROOT" ]; then
    command -v curl >/dev/null 2>&1 || die "curl is required for a standalone install"
    tmp=$(new_tmp)
    url="https://github.com/$REPO/releases/latest/download/$ASSET_NAME"
    say "downloading $url"
    if ! curl -fsSL --retry 2 "$url" -o "$tmp/$ASSET_NAME"; then
        die "could not download the latest Pushnote release from $REPO. Check your network, or run scripts/install.sh from a git checkout."
    fi
    ARCHIVE_ROOT=$(extract_archive "$tmp/$ASSET_NAME" "$tmp/extract")
    ASSET_DIR="$ARCHIVE_ROOT"
fi

# Resolve asset paths from archive vs checkout.
if [ -n "$ASSET_DIR" ]; then
    OVERLAY_BIN="$ASSET_DIR/bin/pushnote-overlay"
    TRAY_BIN="$ASSET_DIR/bin/pushnote-tray"
    SERVICE_DAEMON="$ASSET_DIR/packaging/pushnote.service"
    SERVICE_TRAY="$ASSET_DIR/packaging/pushnote-tray.service"
    DESKTOP_FILE="$ASSET_DIR/packaging/pushnote.desktop"
    ICONS_SRC="$ASSET_DIR/packaging/icons/hicolor"
    WHEELS_GLOB="$ASSET_DIR"
    MODE_SOURCE="archive"
else
    cp_asset() {
        src="$1"
        if [ ! -f "$src" ] && [ "$src" = "$REPO_ROOT/packaging/pushnote.desktop" ] \
            && [ -f "$REPO_ROOT/overlay/packaging/pushnote.desktop" ]; then
            src="$REPO_ROOT/overlay/packaging/pushnote.desktop"
        fi
        [ -f "$src" ] || die "missing packaging file: $src"
        printf '%s' "$src"
    }
    SERVICE_DAEMON=$(cp_asset "$REPO_ROOT/packaging/pushnote.service")
    SERVICE_TRAY=$(cp_asset "$REPO_ROOT/packaging/pushnote-tray.service")
    DESKTOP_FILE=$(cp_asset "$REPO_ROOT/packaging/pushnote.desktop")
    ICONS_SRC="$REPO_ROOT/overlay/packaging/icons/hicolor"
    [ -d "$ICONS_SRC" ] || die "missing icons directory: $ICONS_SRC"

    if [ -n "$PREBUILT_DIR" ]; then
        OVERLAY_BIN="$PREBUILT_DIR/pushnote-overlay"
        TRAY_BIN="$PREBUILT_DIR/pushnote-tray"
    else
        if [ -n "${CARGO_TARGET_DIR:-}" ]; then
            TARGET_DIR="$CARGO_TARGET_DIR/release"
        else
            TARGET_DIR="$REPO_ROOT/overlay/target/release"
        fi
        OVERLAY_BIN="$TARGET_DIR/pushnote-overlay"
        TRAY_BIN="$TARGET_DIR/pushnote-tray"
        if [ ! -x "$OVERLAY_BIN" ] || [ ! -x "$TRAY_BIN" ]; then
            command -v cargo >/dev/null 2>&1 \
                || die "cargo not found and prebuilt binaries are missing; install Rust (rustup) or set PUSHNOTE_PREBUILT_DIR"
            say "building overlay + tray with cargo (this can take a minute)"
            ( cd "$REPO_ROOT/overlay" && cargo build --release ) \
                || die "cargo build --release failed"
        fi
    fi
    [ -x "$OVERLAY_BIN" ] || die "pushnote-overlay binary not found/executable: $OVERLAY_BIN"
    [ -x "$TRAY_BIN" ] || die "pushnote-tray binary not found/executable: $TRAY_BIN"
    WHEELS_GLOB=""
    MODE_SOURCE="checkout"
fi

# ---------------------------------------------------------------------------
# find/install uv and python
# ---------------------------------------------------------------------------

UV_BIN=""
if command -v uv >/dev/null 2>&1; then
    UV_BIN=$(command -v uv)
elif [ -x "$BIN_DIR/uv" ]; then
    UV_BIN="$BIN_DIR/uv"
elif [ -x "$HOME/.local/bin/uv" ]; then
    UV_BIN="$HOME/.local/bin/uv"
else
    if command -v curl >/dev/null 2>&1; then
        say "uv not found; installing uv into $BIN_DIR"
        tmp=$(new_tmp)
        if curl -fsSL https://astral.sh/uv/install.sh -o "$tmp/uv-install.sh" 2>/dev/null; then
            env UV_INSTALL_DIR="$BIN_DIR" UV_NO_MODIFY_PATH=1 sh "$tmp/uv-install.sh" \
                >/dev/null 2>&1 || true
        fi
    fi
    if [ -x "$BIN_DIR/uv" ]; then
        UV_BIN="$BIN_DIR/uv"
    fi
fi

PYTHON312=""
if [ -z "$UV_BIN" ]; then
    if command -v "python$MIN_PYTHON" >/dev/null 2>&1; then
        PYTHON312=$(command -v "python$MIN_PYTHON")
    else
        die "uv is required (or python$MIN_PYTHON); install uv from https://astral.sh/uv and re-run"
    fi
fi

say "installing Python environment in $VENV"
mkdir -p "$APP_DATA"
if [ ! -x "$VENV/bin/python" ]; then
    if [ -n "$UV_BIN" ]; then
        "$UV_BIN" venv --python "$MIN_PYTHON" "$VENV" \
            || die "could not create venv at $VENV (is Python $MIN_PYTHON installed?)"
    else
        "$PYTHON312" -m venv "$VENV" || die "could not create venv at $VENV"
    fi
fi

if [ "$MODE_SOURCE" = "archive" ]; then
    WHEEL=""
    for w in "$ASSET_DIR"/pushnote-*.whl; do
        if [ -f "$w" ]; then
            WHEEL="$w"
            break
        fi
    done
    [ -n "$WHEEL" ] || die "no pushnote-*.whl found in archive"
    say "installing wheel $(basename "$WHEEL")"
    if [ -n "$UV_BIN" ]; then
        "$UV_BIN" pip install --python "$VENV/bin/python" --reinstall "$WHEEL" \
            || die "uv pip install failed"
    else
        "$VENV/bin/python" -m pip install --force-reinstall "$WHEEL" \
            || die "pip install failed"
    fi
else
    say "installing local checkout (editable) from $REPO_ROOT"
    if [ -n "$UV_BIN" ]; then
        "$UV_BIN" pip install --python "$VENV/bin/python" -e "$REPO_ROOT" \
            || die "uv pip install -e failed"
    else
        "$VENV/bin/python" -m pip install -e "$REPO_ROOT" \
            || die "pip install -e failed"
    fi
fi
[ -x "$VENV/bin/pushnote" ] || die "pushnote entry point missing in $VENV"

# ---------------------------------------------------------------------------
# install binaries, desktop, icons, units
# ---------------------------------------------------------------------------

say "installing binaries into $BIN_DIR"
mkdir -p "$BIN_DIR"
install -m 755 "$OVERLAY_BIN" "$BIN_DIR/pushnote-overlay"
install -m 755 "$TRAY_BIN" "$BIN_DIR/pushnote-tray"
ln -sf "$VENV/bin/pushnote" "$BIN_DIR/pushnote"

say "installing icons, desktop entry and systemd user units"
mkdir -p "$ICON_TARGET"
cp -a "$ICONS_SRC/." "$ICON_TARGET/"
mkdir -p "$APPS_DIR"
install -m 644 "$DESKTOP_FILE" "$APPS_DIR/pushnote.desktop"
mkdir -p "$UNITS_DIR"
install -m 644 "$SERVICE_DAEMON" "$UNITS_DIR/pushnote.service"
install -m 644 "$SERVICE_TRAY" "$UNITS_DIR/pushnote-tray.service"
refresh_caches

if systemd_usable; then
    say "enabling and starting systemd user services"
    systemctl --user daemon-reload || true
    if systemctl --user enable pushnote.service pushnote-tray.service; then
        systemctl --user restart pushnote.service pushnote-tray.service \
            >/dev/null 2>&1 || systemctl --user start pushnote.service pushnote-tray.service \
            >/dev/null 2>&1 || true
    else
        echo "warning: could not enable services with systemctl --user" >&2
    fi
else
    say "skipping systemctl (--no-systemd or no user systemd session)"
    echo "  start later with: systemctl --user daemon-reload && systemctl --user enable --now pushnote.service pushnote-tray.service"
fi

# Best-effort doctor run; never fail install because of it.
if [ -x "$BIN_DIR/pushnote" ]; then
    "$BIN_DIR/pushnote" doctor || true
fi

# Old KDE shortcut warning.
KDE_SHORTCUTS="$CONFIG_HOME/kglobalshortcutsrc"
if [ -f "$KDE_SHORTCUTS" ] && grep -Eq 'pushnote toggle|pushnote-hotkey' "$KDE_SHORTCUTS" 2>/dev/null; then
    echo "note: an old KDE custom shortcut still points at 'pushnote toggle' / 'pushnote-hotkey'."
    echo "      Remove it in System Settings -> Shortcuts so it doesn't fire twice."
fi

cat <<EOF

Pushnote installed:
  cli:      $BIN_DIR/pushnote
  overlay:  $BIN_DIR/pushnote-overlay
  tray:     $BIN_DIR/pushnote-tray
  venv:     $VENV
  desktop:  $APPS_DIR/pushnote.desktop
  units:    $UNITS_DIR/pushnote.service, $UNITS_DIR/pushnote-tray.service
  config:   $CONFIG_DIR/config.toml (left untouched)
  state:    $STATE_DIR
  audio:    $AUDIO_DIR

Hotkey: in-app (default Meta+Alt+N; change it in Settings -> Hotkey).
Settings: launch "Pushnote" from your app menu, or run: pushnote-tray --settings
EOF
