#!/usr/bin/env bash
# Build the Pushnote .deb (amd64) with nFPM.
#
# Uses:
#   PUSHNOTE_PREBUILT_DIR   dir with pushnote-overlay + pushnote-tray
#                           (defaults to overlay/target/release, building if needed)
#   PUSHNOTE_DIST_DIR       output dir (default: dist/)
#   PUSHNOTE_BUILD_DIR      staging dir (default: a temp dir, removed on exit)
set -euo pipefail

REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$REPO_ROOT"

die() { echo "build-deb.sh: error: $*" >&2; exit 1; }
say() { echo "==> $*"; }

NFPM=""
if command -v nfpm >/dev/null 2>&1; then
    NFPM=$(command -v nfpm)
elif [ -x "$HOME/.local/bin/nfpm" ]; then
    NFPM="$HOME/.local/bin/nfpm"
else
    cat >&2 <<'EOF'
build-deb.sh: nfpm not found.
Install nFPM (e.g. https://github.com/goreleaser/nfpm/releases):
  go install github.com/goreleaser/nfpm/v2/cmd/nfpm@v2.48.0
  or download a release tarball and put `nfpm` on your PATH / in ~/.local/bin.
EOF
    exit 1
fi

VERSION=$(sed -n 's/^version = "\([0-9][^"]*\)"/\1/p' pyproject.toml | head -n 1)
[ -n "$VERSION" ] || die "could not read project version from pyproject.toml"

UV_BIN=""
if command -v uv >/dev/null 2>&1; then
    UV_BIN=$(command -v uv)
elif [ -x "$HOME/.local/bin/uv" ]; then
    UV_BIN="$HOME/.local/bin/uv"
else
    die "uv is required (https://astral.sh/uv)"
fi

PREBUILT_DIR="${PUSHNOTE_PREBUILT_DIR:-}"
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
        command -v cargo >/dev/null 2>&1 || die "cargo not found and prebuilt binaries missing; set PUSHNOTE_PREBUILT_DIR"
        say "building overlay + tray with cargo"
        ( cd "$REPO_ROOT/overlay" && cargo build --release )
    fi
fi
[ -x "$OVERLAY_BIN" ] || die "pushnote-overlay binary not found/executable: $OVERLAY_BIN"
[ -x "$TRAY_BIN" ] || die "pushnote-tray binary not found/executable: $TRAY_BIN"

DIST_DIR="${PUSHNOTE_DIST_DIR:-$REPO_ROOT/dist}"
mkdir -p "$DIST_DIR"
TEMP_BUILD=0
if [ -n "${PUSHNOTE_BUILD_DIR:-}" ]; then
    BUILD_DIR="$PUSHNOTE_BUILD_DIR"
    rm -rf "$BUILD_DIR"
    mkdir -p "$BUILD_DIR"
else
    BUILD_DIR=$(mktemp -d "${TMPDIR:-/tmp}/pushnote-deb.XXXXXX")
    TEMP_BUILD=1
fi
cleanup() {
    if [ "$TEMP_BUILD" -eq 1 ]; then
        rm -rf "$BUILD_DIR"
    fi
}
trap cleanup EXIT HUP INT TERM

STAGE="$BUILD_DIR/stage"
WHEELS="$BUILD_DIR/wheels"
VENV="$STAGE/opt/pushnote/venv"

say "building wheel"
mkdir -p "$WHEELS"
"$UV_BIN" build --wheel --out-dir "$WHEELS" "$REPO_ROOT" >/dev/null
WHEEL=""
for w in "$WHEELS"/pushnote-*.whl; do
    if [ -f "$w" ]; then
        WHEEL="$w"
        break
    fi
done
[ -n "$WHEEL" ] || die "wheel build produced no pushnote-*.whl"
say "wheel: $(basename "$WHEEL")"

say "creating relocatable venv at /opt/pushnote/venv"
mkdir -p "$STAGE/opt/pushnote"
"$UV_BIN" venv --python 3.12 --relocatable "$VENV" >/dev/null
"$UV_BIN" pip install --python "$VENV/bin/python" "$WHEEL" >/dev/null
find "$VENV" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$VENV" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true

say "staging binaries, units, desktop entry, icons"
mkdir -p "$STAGE/usr/bin" "$STAGE/usr/lib/systemd/user" \
    "$STAGE/usr/share/applications" "$STAGE/usr/share/icons"
install -m 755 "$OVERLAY_BIN" "$STAGE/usr/bin/pushnote-overlay"
install -m 755 "$TRAY_BIN" "$STAGE/usr/bin/pushnote-tray"
cat > "$STAGE/usr/bin/pushnote" <<'EOF'
#!/bin/sh
exec /opt/pushnote/venv/bin/python -m pushnote "$@"
EOF
chmod 755 "$STAGE/usr/bin/pushnote"

sed 's|%h/\.local/bin/pushnote|/usr/bin/pushnote|g' \
    "$REPO_ROOT/packaging/pushnote.service" \
    > "$STAGE/usr/lib/systemd/user/pushnote.service"
sed 's|%h/\.local/bin/pushnote-tray|/usr/bin/pushnote-tray|g' \
    "$REPO_ROOT/packaging/pushnote-tray.service" \
    > "$STAGE/usr/lib/systemd/user/pushnote-tray.service"
chmod 644 "$STAGE/usr/lib/systemd/user/pushnote.service" \
    "$STAGE/usr/lib/systemd/user/pushnote-tray.service"
install -m 644 "$REPO_ROOT/overlay/packaging/pushnote.desktop" \
    "$STAGE/usr/share/applications/pushnote.desktop"
mkdir -p "$STAGE/usr/share/icons/hicolor"
cp -a "$REPO_ROOT/overlay/packaging/icons/hicolor/." \
    "$STAGE/usr/share/icons/hicolor/"

say "staging license and third-party notices"
mkdir -p "$STAGE/usr/share/doc/pushnote"
install -m 644 "$REPO_ROOT/LICENSE" "$STAGE/usr/share/doc/pushnote/LICENSE"
install -m 644 "$REPO_ROOT/THIRD_PARTY_NOTICES.md" \
    "$STAGE/usr/share/doc/pushnote/THIRD_PARTY_NOTICES.md"
install -m 644 "$REPO_ROOT/packaging/copyright" \
    "$STAGE/usr/share/doc/pushnote/copyright"

say "rendering nFPM config and building .deb"
NFPM_CONFIG="$BUILD_DIR/nfpm.yaml"
sed -e "s|@STAGE@|$STAGE|g" \
    -e "s|@VERSION@|$VERSION|g" \
    -e "s|@SCRIPTS@|$REPO_ROOT/packaging|g" \
    "$REPO_ROOT/packaging/nfpm.yaml" > "$NFPM_CONFIG"

OUT_DEB="$DIST_DIR/pushnote_${VERSION}_amd64.deb"
"$NFPM" pkg --config "$NFPM_CONFIG" --packager deb --target "$OUT_DEB"

INSTALLED_SIZE=$(du -sh "$STAGE/opt/pushnote" | awk '{print $1}')
say "built $OUT_DEB"
echo "  deb size:        $(du -h "$OUT_DEB" | awk '{print $1}')"
echo "  /opt/pushnote:   $INSTALLED_SIZE"
