"""GitHub-release update checker, asset downloader and installer hand-off.

Standard library only (urllib). Network calls never raise from
``check_for_update``; failures come back as ``{"ok": False, "error": ...}``.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import __version__, paths

log = logging.getLogger("pushnote.updater")

GITHUB_REPO = "MikeCase/pushnote"
API_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"
CHECKSUM_WINDOWS_ASSET = "SHA256SUMS-windows"
CHECKSUM_LINUX_ASSET = "SHA256SUMS"
DEFAULT_TIMEOUT = 6.0
CHUNK_SIZE = 64 * 1024

WINDOWS_SETUP_TEMPLATE = "Pushnote-Setup-{version}.exe"
WINDOWS_ZIP_ASSET = "pushnote-windows-x86_64.zip"
LINUX_DEB_TEMPLATE = "pushnote_{version}_amd64.deb"
LINUX_TARBALL_ASSET = "pushnote-linux-x86_64.tar.gz"

WINDOWS_INSTALLER_ARGS = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]

# subprocess exposes these only on Windows; mirror the values for portable
# argument building (tests inject a fake Popen).
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_AGENT = f"pushnote/{__version__}"
_VERSION_RE = re.compile(
    r"^[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?(?:\+[0-9A-Za-z.-]+)?$"
)


class UpdateError(Exception):
    """Raised by download/install helpers on failure."""


# ---------------------------------------------------------------------------
# errors / timestamps
# ---------------------------------------------------------------------------


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def short_error(exc: object) -> str:
    """One-line, bounded description of an exception or message."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            msg = "release not found (HTTP 404)"
        elif exc.code in (403, 429):
            msg = f"GitHub API rate limit or access denied (HTTP {exc.code})"
        else:
            msg = f"GitHub API error: HTTP {exc.code}"
    elif isinstance(exc, urllib.error.URLError):
        msg = f"network error: {exc.reason}"
    elif isinstance(exc, (TimeoutError, socket.timeout)):
        msg = "request timed out"
    elif isinstance(exc, json.JSONDecodeError):
        msg = "invalid JSON from GitHub API"
    else:
        msg = str(exc) or type(exc).__name__
    msg = " ".join(msg.split())
    return msg[:200]


def error_result(exc: object) -> dict:
    return {"ok": False, "error": short_error(exc), "checked_at": _iso_now()}


# ---------------------------------------------------------------------------
# version comparison
# ---------------------------------------------------------------------------


def parse_version(tag: object) -> tuple[tuple[int, ...], str | None] | None:
    """Parse ``v0.2.3`` / ``0.2.2`` into (numeric tuple, pre-release id)."""
    if not isinstance(tag, str):
        return None
    text = tag.strip()
    match = _VERSION_RE.match(text)
    if not match:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    prerelease = match.group(2)
    return numbers, prerelease


def _padded(numbers: tuple[int, ...], width: int) -> tuple[int, ...]:
    return numbers + (0,) * (width - len(numbers))


def is_newer(latest_tag: object, current: object) -> bool:
    """True when ``latest_tag`` is strictly newer than ``current``.

    Unparsable versions compare as not newer (safe: never nag about garbage).
    """
    latest = parse_version(latest_tag)
    current_parsed = parse_version(current)
    if latest is None or current_parsed is None:
        return False
    l_num, l_pre = latest
    c_num, c_pre = current_parsed
    width = max(len(l_num), len(c_num))
    l_pad = _padded(l_num, width)
    c_pad = _padded(c_num, width)
    if l_pad != c_pad:
        return l_pad > c_pad
    # Same numeric version: a final release beats a pre-release; two
    # pre-releases of the same number are not "newer".
    if l_pre is None and c_pre is not None:
        return True
    return False


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    return {"User-Agent": _AGENT, "Accept": accept}


def _open_url(
    opener: Callable | None,
    url: str,
    timeout: float,
    *,
    headers: dict[str, str] | None = None,
):
    if opener is not None:
        return opener(url, timeout=timeout)
    req = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(req, timeout=timeout)


def _read_all(resp) -> bytes:
    try:
        data = resp if isinstance(resp, (bytes, bytearray)) else resp.read()
        if isinstance(data, str):
            data = data.encode("utf-8")
        return bytes(data)
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _as_stream(resp):
    """Return an object with ``read(n)`` plus a close; bytes become BytesIO."""
    if isinstance(resp, (bytes, bytearray)):
        return io.BytesIO(resp)
    if isinstance(resp, str):
        return io.BytesIO(resp.encode("utf-8"))
    if hasattr(resp, "read"):
        return resp
    data = _read_all(resp)
    return io.BytesIO(data)


# ---------------------------------------------------------------------------
# update check
# ---------------------------------------------------------------------------


def _parse_assets(raw_assets: object) -> list[dict]:
    assets: list[dict] = []
    if not isinstance(raw_assets, list):
        return assets
    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        url = item.get("browser_download_url") or item.get("url")
        if not isinstance(url, str) or not url:
            continue
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int):
            size = 0
        assets.append({"name": name, "url": url, "size": size})
    return assets


PLATFORM_WINDOWS = "windows"
PLATFORM_LINUX = "linux"

ASSETS_PENDING_ERROR = "release assets are not ready yet"


def _platform_name(platform: str | None = None) -> str:
    """Normalise an injected platform ("win32", "windows", "linux") for asset checks."""
    raw = platform.strip().lower() if isinstance(platform, str) else ""
    if not raw:
        return PLATFORM_WINDOWS if paths.is_windows() else PLATFORM_LINUX
    if raw.startswith("win"):
        return PLATFORM_WINDOWS
    return PLATFORM_LINUX


def _tag_version(tag: str) -> str:
    text = tag.strip()
    if text[:1] in ("v", "V"):
        return text[1:]
    return text


def required_assets(tag: str, platform: str | None = None) -> list[str]:
    """Asset names a release must publish before it is installable on ``platform``.

    The release workflow creates the GitHub release from the Linux job before
    the Windows job uploads its files, so a newer tag can exist while one
    platform's assets are still missing.
    """
    version = _tag_version(tag)
    if _platform_name(platform) == PLATFORM_WINDOWS:
        return [WINDOWS_SETUP_TEMPLATE.format(version=version), CHECKSUM_WINDOWS_ASSET]
    return [
        LINUX_TARBALL_ASSET,
        LINUX_DEB_TEMPLATE.format(version=version),
        CHECKSUM_LINUX_ASSET,
    ]


def _asset_names(assets: object) -> set[str]:
    names: set[str] = set()
    if not isinstance(assets, (list, tuple)):
        return names
    for asset in assets:
        name = asset.get("name") if isinstance(asset, dict) else asset
        if isinstance(name, str) and name:
            names.add(name.lower())
    return names


def missing_assets(tag: str, assets: object, platform: str | None = None) -> list[str]:
    """Required asset names missing from ``assets`` (case-insensitive compare)."""
    present = _asset_names(assets)
    return [
        name for name in required_assets(tag, platform) if name.lower() not in present
    ]


def assets_ready(tag: str, assets: object, platform: str | None = None) -> bool:
    """True when the release for ``tag`` has every asset this platform needs."""
    return not missing_assets(tag, assets, platform)


def check_for_update(
    current_version: str = __version__,
    opener: Callable | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    platform: str | None = None,
) -> dict:
    """Query the latest GitHub release; never raises.

    A newer tag only counts as an available update once this platform's assets
    (and its checksum file) are in the release. While they are still missing —
    the release is published before the Windows job uploads its files —
    ``has_update`` is false and ``pending`` is true.
    """
    checked_at = _iso_now()
    try:
        resp = _open_url(
            opener,
            API_LATEST_RELEASE_URL,
            timeout,
            headers=_headers(),
        )
        body = _read_all(resp)
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("release response is not a JSON object")
        tag = data.get("tag_name")
        if not isinstance(tag, str) or not tag.strip():
            raise ValueError("release response missing tag_name")
        tag = tag.strip()
        html_url = data.get("html_url")
        if not isinstance(html_url, str) or not html_url.strip():
            html_url = f"{RELEASES_URL}/tag/{tag}"
        assets = _parse_assets(data.get("assets"))
        newer = is_newer(tag, current_version)
        ready = newer and assets_ready(tag, assets, platform)
        return {
            "ok": True,
            "current": current_version,
            "latest": tag,
            "has_update": ready,
            "pending": bool(newer and not ready),
            "release_url": html_url,
            "checked_at": checked_at,
            "assets": assets,
        }
    except Exception as exc:  # noqa: BLE001
        msg = short_error(exc)
        if isinstance(exc, ValueError) and "release response" in msg:
            pass
        return {"ok": False, "error": msg, "checked_at": checked_at}


# ---------------------------------------------------------------------------
# checksums / downloads
# ---------------------------------------------------------------------------


def parse_checksums(text: str) -> dict[str, str]:
    """Parse ``<hex>  <relpath>`` lines into ``{basename: hex}``."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not match:
            continue
        digest = match.group(1).lower()
        rel = match.group(2).strip().replace("\\", "/")
        name = rel.rsplit("/", 1)[-1]
        if name:
            out[name] = digest
    return out


def _checksum_asset_order(asset_name: str) -> list[str]:
    lower = asset_name.lower()
    if lower.endswith(".exe") or "windows" in lower:
        return [CHECKSUM_WINDOWS_ASSET, CHECKSUM_LINUX_ASSET]
    return [CHECKSUM_LINUX_ASSET, CHECKSUM_WINDOWS_ASSET]


def fetch_checksums(
    update: dict,
    asset_name: str,
    opener: Callable | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """Expected sha256 hex digest for ``asset_name``, or None if unavailable."""
    assets = update.get("assets") if isinstance(update, dict) else None
    if not isinstance(assets, list):
        return None
    by_name = {
        str(a.get("name")): a
        for a in assets
        if isinstance(a, dict) and isinstance(a.get("name"), str)
    }
    wanted = asset_name.lower()
    for checksum_name in _checksum_asset_order(asset_name):
        asset = by_name.get(checksum_name)
        if asset is None:
            continue
        url = asset.get("url")
        if not isinstance(url, str) or not url:
            continue
        try:
            resp = _open_url(opener, url, timeout, headers=_headers("text/plain"))
            body = _read_all(resp).decode("utf-8", "replace")
            checksums = parse_checksums(body)
        except Exception as exc:  # noqa: BLE001
            log.debug("could not fetch %s: %s", checksum_name, exc)
            continue
        for name, digest in checksums.items():
            if name.lower() == wanted:
                return digest
    return None


def _find_asset(update: dict, asset_name: str) -> dict:
    assets = update.get("assets") if isinstance(update, dict) else None
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and asset.get("name") == asset_name:
                return asset
        # Case-insensitive fallback for filesystems that change case.
        lowered = asset_name.lower()
        for asset in assets:
            if (
                isinstance(asset, dict)
                and isinstance(asset.get("name"), str)
                and asset["name"].lower() == lowered
            ):
                return asset
    raise UpdateError(f"release asset not found: {asset_name}")


def download_release_asset(
    update: dict,
    asset_name: str,
    dest: Path | str,
    opener: Callable | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    expected_sha256: str | None = None,
) -> Path:
    """Stream a release asset to ``dest`` (temp file + atomic rename)."""
    asset = _find_asset(update, asset_name)
    url = asset.get("url")
    if not isinstance(url, str) or not url:
        raise UpdateError(f"release asset has no URL: {asset_name}")
    dest_path = Path(dest).expanduser()
    if dest_path.is_dir():
        dest_path = dest_path / asset_name
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError(f"cannot create download folder: {exc}") from exc

    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=dest_path.name + ".", suffix=".part", dir=str(dest_path.parent)
        )
        hasher = hashlib.sha256()
        try:
            resp = _open_url(
                opener, url, timeout, headers=_headers("application/octet-stream")
            )
            stream = _as_stream(resp)
        except Exception as exc:  # noqa: BLE001
            os.close(fd)
            raise UpdateError(short_error(exc)) from exc
        if isinstance(stream, (bytes, bytearray, str)):
            stream = io.BytesIO(
                stream.encode("utf-8") if isinstance(stream, str) else bytes(stream)
            )
        try:
            with os.fdopen(fd, "wb") as fh:
                while True:
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    hasher.update(chunk)
                    fh.write(chunk)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
        except UpdateError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(f"download failed: {short_error(exc)}") from exc
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
        if expected_sha256:
            actual = hasher.hexdigest()
            if actual.lower() != expected_sha256.strip().lower():
                raise UpdateError(
                    f"checksum mismatch for {asset_name}: "
                    f"expected {expected_sha256.strip()[:12]}…, got {actual[:12]}…"
                )
        os.replace(tmp_name, dest_path)
        tmp_name = None
        return dest_path
    except UpdateError:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise UpdateError(f"download failed: {exc}") from exc


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def _has_asset(update: dict, asset_name: str) -> bool:
    try:
        _find_asset(update, asset_name)
        return True
    except UpdateError:
        return False


def detect_deb_install() -> bool:
    """True when Pushnote was installed from the .deb package."""
    try:
        if Path("/opt/pushnote").exists():
            return True
    except OSError:
        pass
    try:
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        cp = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}", "pushnote"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
            **kwargs,
        )
    except Exception:  # noqa: BLE001
        return False
    if cp.returncode != 0:
        return False
    status = " ".join((cp.stdout or "").split())
    return "install ok installed" in status


def spawn_installer(
    installer_path: str,
    args: list[str] | None = None,
    *,
    platform: str | None = None,
    delay: float = 0.0,
    spawner: Callable | None = None,
) -> None:
    """Launch the installer detached, optionally after a short delay."""
    plat = platform or sys.platform
    argv = [str(installer_path), *(args or [])]

    def launch() -> None:
        try:
            if spawner is not None:
                popen = spawner
            else:
                popen = subprocess.Popen
            if plat.startswith("win"):
                flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
                popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
            else:
                popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    start_new_session=True,
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("could not launch installer %s: %s", installer_path, exc)

    if delay > 0:
        timer = threading.Timer(delay, launch)
        timer.daemon = True
        timer.start()
    else:
        launch()


def _download_checked(
    update: dict,
    asset_name: str,
    dest: Path,
    *,
    opener: Callable | None,
    timeout: float,
) -> Path:
    assets = update.get("assets") if isinstance(update, dict) else None
    names = {
        a.get("name")
        for a in (assets or [])
        if isinstance(a, dict) and isinstance(a.get("name"), str)
    }
    present = [n for n in _checksum_asset_order(asset_name) if n in names]
    if not present:
        log.info(
            "no published checksum asset for %s; skipping verification", asset_name
        )
        expected = None
    else:
        expected = fetch_checksums(update, asset_name, opener=opener, timeout=timeout)
        if expected is None:
            raise UpdateError(
                f"could not verify {asset_name}: checksum unavailable in {present[0]}"
            )
    return download_release_asset(
        update,
        asset_name,
        dest,
        opener=opener,
        timeout=timeout,
        expected_sha256=expected,
    )


def _install_windows(
    update: dict,
    tag: str,
    version: str,
    *,
    opener: Callable | None,
    timeout: float,
    home: Path,
    localappdata: str | None,
    spawner: Callable | None,
    spawn_delay: float,
) -> dict:
    asset_name = WINDOWS_SETUP_TEMPLATE.format(version=version)
    if not _has_asset(update, asset_name):
        raise UpdateError(f"release asset not found: {asset_name}")
    base = (
        localappdata
        or os.environ.get("LOCALAPPDATA")
        or str(home / "AppData" / "Local")
    )
    dest = Path(base).expanduser() / "pushnote" / "updates" / asset_name
    downloaded = _download_checked(
        update, asset_name, dest, opener=opener, timeout=timeout
    )
    spawn_installer(
        str(downloaded),
        list(WINDOWS_INSTALLER_ARGS),
        platform="win32",
        delay=spawn_delay,
        spawner=spawner,
    )
    return {"ok": True, "installing": True, "version": tag}


def _install_linux(
    update: dict,
    tag: str,
    version: str,
    *,
    opener: Callable | None,
    timeout: float,
    home: Path,
    is_deb: bool,
) -> dict:
    deb_install = detect_deb_install() if is_deb is None else bool(is_deb)
    if deb_install:
        asset_name = LINUX_DEB_TEMPLATE.format(version=version)
        if not _has_asset(update, asset_name):
            raise UpdateError(f"release asset not found: {asset_name}")
        dest_dir = home / "Downloads" / "Pushnote"
        dest = dest_dir / asset_name
        downloaded = _download_checked(
            update, asset_name, dest, opener=opener, timeout=timeout
        )
        command = f"sudo apt install {shlex.quote(str(downloaded))}"
        return {
            "ok": True,
            "downloaded": True,
            "path": str(downloaded),
            "command": command,
            "version": tag,
        }

    asset_name = LINUX_TARBALL_ASSET
    if not _has_asset(update, asset_name):
        raise UpdateError(f"release asset not found: {asset_name}")
    dest_dir = home / "Downloads" / "Pushnote"
    dest = dest_dir / asset_name
    downloaded = _download_checked(
        update, asset_name, dest, opener=opener, timeout=timeout
    )
    archive = shlex.quote(str(downloaded))
    extract_dir = "/tmp/pushnote-update"
    installer = f"{extract_dir}/scripts/install.sh"
    command = (
        f"mkdir -p {extract_dir} && "
        f"tar -xzf {archive} -C {extract_dir} ./scripts/install.sh && "
        f"bash {installer} --update --from-archive {archive}"
    )
    return {
        "ok": True,
        "downloaded": True,
        "path": str(downloaded),
        "command": command,
        "version": tag,
    }


def install_update(
    update: dict,
    *,
    platform: str | None = None,
    opener: Callable | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    home: Path | str | None = None,
    localappdata: Path | str | None = None,
    spawner: Callable | None = None,
    spawn_delay: float = 0.5,
    is_deb: bool | None = None,
) -> dict:
    """Download (and on Windows launch) the newer release. Never raises."""
    try:
        if not isinstance(update, dict):
            return {"ok": False, "error": "no update information"}
        if not update.get("ok"):
            return {
                "ok": False,
                "error": short_error(update.get("error") or "update check failed"),
            }
        if update.get("pending"):
            return {"ok": False, "error": ASSETS_PENDING_ERROR}
        if not update.get("has_update"):
            return {"ok": False, "error": "up to date"}
        tag = update.get("latest")
        if not isinstance(tag, str) or not tag.strip():
            return {"ok": False, "error": "update has no release tag"}
        tag = tag.strip()
        if not parse_version(tag):
            return {"ok": False, "error": f"unrecognised release tag: {tag}"}
        version = _tag_version(tag)
        plat = _platform_name(platform)
        missing = missing_assets(tag, update.get("assets"), plat)
        if missing:
            return {
                "ok": False,
                "error": f"{ASSETS_PENDING_ERROR} (missing: {', '.join(missing)})",
            }
        home_path = Path(home).expanduser() if home is not None else Path.home()
        if plat == PLATFORM_WINDOWS:
            return _install_windows(
                update,
                tag,
                version,
                opener=opener,
                timeout=timeout,
                home=home_path,
                localappdata=str(localappdata) if localappdata is not None else None,
                spawner=spawner,
                spawn_delay=spawn_delay,
            )
        return _install_linux(
            update,
            tag,
            version,
            opener=opener,
            timeout=timeout,
            home=home_path,
            is_deb=is_deb,
        )
    except UpdateError as exc:
        return {"ok": False, "error": short_error(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": short_error(exc)}


__all__ = [
    "API_LATEST_RELEASE_URL",
    "GITHUB_REPO",
    "UpdateError",
    "assets_ready",
    "check_for_update",
    "detect_deb_install",
    "download_release_asset",
    "error_result",
    "fetch_checksums",
    "install_update",
    "is_newer",
    "missing_assets",
    "parse_checksums",
    "parse_version",
    "required_assets",
    "short_error",
    "spawn_installer",
]
