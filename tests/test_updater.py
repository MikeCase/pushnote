import hashlib
import json
import shlex
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from pushnote import __version__, updater
from pushnote.updater import (
    API_LATEST_RELEASE_URL,
    UpdateError,
    assets_ready,
    check_for_update,
    detect_deb_install,
    download_release_asset,
    fetch_checksums,
    install_update,
    is_newer,
    parse_checksums,
    parse_version,
    required_assets,
    spawn_installer,
)

REPO = "MikeCase/pushnote"


class FakeResponse:
    def __init__(self, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._data = bytes(body)
        self.closed = False

    def read(self, size=-1):
        if size is None or size < 0:
            chunk, self._data = self._data, b""
            return chunk
        chunk, self._data = self._data[:size], self._data[size:]
        return chunk

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, timeout=None, **kwargs):
        self.calls.append((url, timeout, kwargs))
        value = self.responses.get(url)
        if value is None:
            raise AssertionError(f"unexpected URL: {url}")
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, list):
            return FakeResponse(value.pop(0))
        return FakeResponse(value)


def release_payload(tag="v0.2.3", assets=None, html_url=None, **overrides):
    if assets is None:
        assets = [
            {
                "name": "Pushnote-Setup-0.2.3.exe",
                "browser_download_url": f"https://example.test/setup.exe",
                "size": 123,
            },
            {
                "name": "pushnote-windows-x86_64.zip",
                "browser_download_url": "https://example.test/win.zip",
                "size": 456,
            },
            {
                "name": "SHA256SUMS-windows",
                "browser_download_url": "https://example.test/SHA256SUMS-windows",
                "size": 100,
            },
            {
                "name": "pushnote_0.2.3_amd64.deb",
                "browser_download_url": "https://example.test/pushnote.deb",
                "size": 789,
            },
            {
                "name": "pushnote-linux-x86_64.tar.gz",
                "browser_download_url": "https://example.test/linux.tar.gz",
                "size": 321,
            },
            {
                "name": "SHA256SUMS",
                "browser_download_url": "https://example.test/SHA256SUMS",
                "size": 90,
            },
        ]
    payload = {
        "tag_name": tag,
        "html_url": html_url or f"https://github.com/{REPO}/releases/tag/{tag}",
        "assets": assets,
    }
    payload.update(overrides)
    return json.dumps(payload)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# version parsing / comparison
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("v0.2.3", ((0, 2, 3), None)),
        ("0.2.2", ((0, 2, 2), None)),
        ("V1.2", ((1, 2), None)),
        ("v0.2.4-rc1", ((0, 2, 4), "rc1")),
        ("v0.2.4+build.5", ((0, 2, 4), None)),
        ("garbage", None),
        ("", None),
        (None, None),
        ("v", None),
    ],
)
def test_parse_version(tag, expected):
    assert parse_version(tag) == expected


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("v0.2.3", "0.2.2", True),
        ("0.2.3", "0.2.2", True),
        ("v0.2.3", "v0.2.2", True),
        ("v0.2.3", "0.2.3", False),
        ("0.2.2", "0.2.2", False),
        ("v0.2.1", "0.2.2", False),
        ("v0.2.10", "0.2.9", True),
        ("v1.0", "0.9.9", True),
        ("v0.2.3", "0.2.3-rc1", True),
        ("v0.2.3-rc1", "0.2.3", False),
        ("v0.2.3-rc1", "0.2.3-rc1", False),
        ("v0.2.3", "0.2", True),
        ("v0.2.3.1", "0.2.3", True),
        ("nightly", "0.2.2", False),
        ("v0.2.3", "not-a-version", False),
        ("", "0.2.2", False),
        (None, "0.2.2", False),
    ],
)
def test_is_newer(latest, current, expected):
    assert is_newer(latest, current) is expected


def test_check_headers_identify_pushnote():
    headers = updater._headers()
    assert headers["User-Agent"] == f"pushnote/{__version__}"
    assert "github" in headers["Accept"]


# ---------------------------------------------------------------------------
# check_for_update
# ---------------------------------------------------------------------------


def test_required_assets_and_assets_ready_per_platform():
    assert required_assets("v0.2.5", "windows") == [
        "Pushnote-Setup-0.2.5.exe",
        "SHA256SUMS-windows",
    ]
    assert required_assets("0.2.5", "win32") == [
        "Pushnote-Setup-0.2.5.exe",
        "SHA256SUMS-windows",
    ]
    assert required_assets("v0.2.5", "linux") == [
        "pushnote-linux-x86_64.tar.gz",
        "pushnote_0.2.5_amd64.deb",
        "SHA256SUMS",
    ]
    # Case-insensitive names, and plain strings work as well as parsed asset dicts.
    windows = [{"name": "pushnote-setup-0.2.5.EXE"}, {"name": "sha256sums-windows"}]
    assert assets_ready("v0.2.5", windows, "windows") is True
    assert assets_ready("v0.2.5", [], "windows") is False
    assert assets_ready("v0.2.5", ["pushnote-linux-x86_64.tar.gz"], "windows") is False
    linux = [
        {"name": "pushnote-linux-x86_64.tar.gz"},
        {"name": "pushnote_0.2.5_amd64.deb"},
        {"name": "SHA256SUMS"},
    ]
    assert assets_ready("v0.2.5", linux, "linux") is True
    assert assets_ready("v0.2.5", linux[:2], "linux") is False, "checksum missing"
    assert assets_ready("v0.2.5", linux[:1] + linux[2:], "linux") is False, (
        "deb missing"
    )


def test_check_for_update_has_update():
    opener = FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    result = check_for_update("0.2.2", opener=opener, platform="windows")
    assert result["ok"] is True
    assert result["current"] == "0.2.2"
    assert result["latest"] == "v0.2.3"
    assert result["has_update"] is True
    assert result["pending"] is False
    assert result["release_url"] == f"https://github.com/{REPO}/releases/tag/v0.2.3"
    assert result["assets"][0] == {
        "name": "Pushnote-Setup-0.2.3.exe",
        "url": "https://example.test/setup.exe",
        "size": 123,
    }
    assert [a["name"] for a in result["assets"]][:2] == [
        "Pushnote-Setup-0.2.3.exe",
        "pushnote-windows-x86_64.zip",
    ]
    checked = datetime.fromisoformat(result["checked_at"])
    assert checked.tzinfo is not None
    assert opener.calls == [(API_LATEST_RELEASE_URL, 6.0, {})]


def test_check_for_update_up_to_date():
    opener = FakeOpener({API_LATEST_RELEASE_URL: release_payload(tag="v0.2.2")})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is True
    assert result["latest"] == "v0.2.2"
    assert result["has_update"] is False
    assert result["pending"] is False


def test_check_for_update_older_tag_is_not_pending():
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: release_payload(tag="v0.2.1", assets=[])}
    )
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is True
    assert result["has_update"] is False
    assert result["pending"] is False


def test_check_for_update_windows_ready_with_new_tag():
    assets = [
        {
            "name": "Pushnote-Setup-0.2.5.exe",
            "browser_download_url": "https://example.test/setup-0.2.5.exe",
            "size": 123,
        },
        {
            "name": "SHA256SUMS-windows",
            "browser_download_url": "https://example.test/SHA256SUMS-windows",
            "size": 100,
        },
    ]
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: release_payload(tag="v0.2.5", assets=assets)}
    )
    result = check_for_update("0.2.2", opener=opener, platform="windows")
    assert result["ok"] is True
    assert result["current"] == "0.2.2"
    assert result["latest"] == "v0.2.5"
    assert result["has_update"] is True
    assert result["pending"] is False
    assert result["release_url"] == f"https://github.com/{REPO}/releases/tag/v0.2.5"
    assert "checked_at" in result
    assert [a["name"] for a in result["assets"]] == [
        "Pushnote-Setup-0.2.5.exe",
        "SHA256SUMS-windows",
    ]


def test_check_for_update_pending_when_windows_assets_missing():
    # The release workflow publishes the GitHub release from the Linux job before the
    # Windows job uploads its assets: the tag is newer but only Linux files exist.
    assets = [
        {
            "name": "pushnote-linux-x86_64.tar.gz",
            "browser_download_url": "https://example.test/linux.tar.gz",
            "size": 321,
        },
        {
            "name": "pushnote_0.2.5_amd64.deb",
            "browser_download_url": "https://example.test/pushnote.deb",
            "size": 789,
        },
        {
            "name": "SHA256SUMS",
            "browser_download_url": "https://example.test/SHA256SUMS",
            "size": 90,
        },
    ]
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: release_payload(tag="v0.2.5", assets=assets)}
    )
    result = check_for_update("0.2.2", opener=opener, platform="windows")
    assert result["ok"] is True
    assert result["current"] == "0.2.2"
    assert result["latest"] == "v0.2.5"
    assert result["has_update"] is False
    assert result["pending"] is True
    assert result["release_url"] == f"https://github.com/{REPO}/releases/tag/v0.2.5"
    assert "checked_at" in result
    assert len(result["assets"]) == 3

    # Only the installer uploaded, checksum file still missing: still pending.
    opener = FakeOpener(
        {
            API_LATEST_RELEASE_URL: release_payload(
                tag="v0.2.5",
                assets=[
                    {
                        "name": "Pushnote-Setup-0.2.5.exe",
                        "url": "https://example.test/setup.exe",
                    }
                ],
            )
        }
    )
    result = check_for_update("0.2.2", opener=opener, platform="windows")
    assert result["has_update"] is False
    assert result["pending"] is True


def test_check_for_update_linux_ready_and_pending():
    assets = [
        {
            "name": "pushnote-linux-x86_64.tar.gz",
            "url": "https://example.test/linux.tar.gz",
        },
        {
            "name": "pushnote_0.2.5_amd64.deb",
            "url": "https://example.test/pushnote.deb",
        },
        {"name": "SHA256SUMS", "url": "https://example.test/SHA256SUMS"},
    ]
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: release_payload(tag="v0.2.5", assets=assets)}
    )
    result = check_for_update("0.2.2", opener=opener, platform="linux")
    assert result["ok"] is True
    assert result["latest"] == "v0.2.5"
    assert result["has_update"] is True
    assert result["pending"] is False

    # Missing the .deb (or the checksum file) keeps the update pending on Linux.
    for subset in (assets[:1] + assets[2:], assets[:2]):
        opener = FakeOpener(
            {API_LATEST_RELEASE_URL: release_payload(tag="v0.2.5", assets=subset)}
        )
        result = check_for_update("0.2.2", opener=opener, platform="linux")
        assert result["has_update"] is False
        assert result["pending"] is True


def test_check_for_update_falls_back_to_constructed_release_url():
    payload = json.loads(release_payload())
    payload.pop("html_url")
    opener = FakeOpener({API_LATEST_RELEASE_URL: json.dumps(payload)})
    result = check_for_update("0.2.2", opener=opener)
    assert result["release_url"] == f"https://github.com/{REPO}/releases/tag/v0.2.3"


def test_check_for_update_404_is_reported_not_raised():
    err = HTTPError(API_LATEST_RELEASE_URL, 404, "Not Found", None, None)
    opener = FakeOpener({API_LATEST_RELEASE_URL: err})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "404" in result["error"]
    assert "release not found" in result["error"]
    assert "checked_at" in result


def test_check_for_update_rate_limit_is_reported_not_raised():
    err = HTTPError(API_LATEST_RELEASE_URL, 403, "rate limit exceeded", None, None)
    opener = FakeOpener({API_LATEST_RELEASE_URL: err})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "rate limit" in result["error"].lower()


def test_check_for_update_bad_json_is_reported_not_raised():
    opener = FakeOpener({API_LATEST_RELEASE_URL: "not json"})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "JSON" in result["error"] or "json" in result["error"]


def test_check_for_update_missing_tag_is_reported_not_raised():
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: json.dumps({"assets": [], "html_url": "x"})}
    )
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "tag_name" in result["error"]


def test_check_for_update_network_and_timeout_errors():
    opener = FakeOpener(
        {API_LATEST_RELEASE_URL: URLError(socket.gaierror("name resolution"))}
    )
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "network error" in result["error"]

    opener = FakeOpener({API_LATEST_RELEASE_URL: TimeoutError("timed out")})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "timed out" in result["error"]

    opener = FakeOpener({API_LATEST_RELEASE_URL: RuntimeError("boom")})
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is False
    assert "boom" in result["error"]


def test_check_for_update_bad_assets_are_ignored():
    opener = FakeOpener(
        {
            API_LATEST_RELEASE_URL: release_payload(
                assets=[
                    {"name": "", "browser_download_url": "x"},
                    {"name": "only-name"},
                    "nope",
                    {"name": "ok", "url": "https://example.test/ok", "size": "big"},
                ]
            )
        }
    )
    result = check_for_update("0.2.2", opener=opener)
    assert result["ok"] is True
    assert result["assets"] == [
        {"name": "ok", "url": "https://example.test/ok", "size": 0}
    ]


# ---------------------------------------------------------------------------
# checksums
# ---------------------------------------------------------------------------


def test_parse_checksums_basename_matching():
    text = (
        f"{'a' * 64}  Pushnote-Setup-0.2.3.exe\n"
        f"{'B' * 64} *dist/pushnote-linux-x86_64.tar.gz\n"
        "\n# comment\nnot a line\n"
        f"{'c' * 64}  bin\\pushnote-overlay.exe\n"
    )
    parsed = parse_checksums(text)
    assert parsed["Pushnote-Setup-0.2.3.exe"] == "a" * 64
    assert parsed["pushnote-linux-x86_64.tar.gz"] == "b" * 64
    assert parsed["pushnote-overlay.exe"] == "c" * 64


def test_fetch_checksums_prefers_matching_file():
    win_sums = f"{'1' * 64}  Pushnote-Setup-0.2.3.exe\n"
    linux_sums = f"{'2' * 64}  pushnote_0.2.3_amd64.deb\n"
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": win_sums,
            "https://example.test/SHA256SUMS": linux_sums,
        }
    )
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    assert (
        fetch_checksums(update, "Pushnote-Setup-0.2.3.exe", opener=opener) == "1" * 64
    )
    assert (
        fetch_checksums(update, "pushnote_0.2.3_amd64.deb", opener=opener) == "2" * 64
    )
    # For a .deb only SHA256SUMS is consulted first.
    assert [c[0] for c in opener.calls] == [
        "https://example.test/SHA256SUMS-windows",
        "https://example.test/SHA256SUMS",
    ]


def test_fetch_checksums_missing_asset_or_entry_returns_none():
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    assert fetch_checksums(update, "unknown.bin", opener=FakeOpener({})) is None
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": f"{'3' * 64}  other.exe\n",
            "https://example.test/SHA256SUMS": f"{'4' * 64}  other.deb\n",
        }
    )
    assert fetch_checksums(update, "missing.exe", opener=opener) is None
    # Network error fetching a checksum file is treated as unavailable.
    failing = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": URLError("offline"),
            "https://example.test/SHA256SUMS": URLError("offline"),
        }
    )
    assert fetch_checksums(update, "missing.exe", opener=failing) is None


# ---------------------------------------------------------------------------
# download_release_asset
# ---------------------------------------------------------------------------


def test_download_release_asset_streams_to_file(tmp_path):
    body = b"x" * (updater.CHUNK_SIZE * 2 + 17)
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    opener = FakeOpener({"https://example.test/setup.exe": body})
    dest = tmp_path / "nested" / "setup.exe"
    got = download_release_asset(
        update, "Pushnote-Setup-0.2.3.exe", dest, opener=opener
    )
    assert got == dest
    assert dest.read_bytes() == body
    assert not list(dest.parent.glob("*.part"))


def test_download_release_asset_verifies_checksum(tmp_path):
    body = b"installer-bytes"
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    dest = tmp_path / "setup.exe"
    opener = FakeOpener({"https://example.test/setup.exe": body})
    download_release_asset(
        update,
        "Pushnote-Setup-0.2.3.exe",
        dest,
        opener=opener,
        expected_sha256=sha(body),
    )
    assert dest.read_bytes() == body

    dest2 = tmp_path / "bad.exe"
    with pytest.raises(UpdateError) as excinfo:
        download_release_asset(
            update,
            "Pushnote-Setup-0.2.3.exe",
            dest2,
            opener=FakeOpener({"https://example.test/setup.exe": body}),
            expected_sha256="0" * 64,
        )
    assert "checksum mismatch" in str(excinfo.value)
    assert not dest2.exists()
    assert not list(tmp_path.glob("*.part"))


def test_download_release_asset_errors(tmp_path):
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    with pytest.raises(UpdateError) as excinfo:
        download_release_asset(
            update, "nope.exe", tmp_path / "x", opener=FakeOpener({})
        )
    assert "not found" in str(excinfo.value)

    opener = FakeOpener({"https://example.test/setup.exe": URLError("offline")})
    with pytest.raises(UpdateError) as excinfo:
        download_release_asset(
            update, "Pushnote-Setup-0.2.3.exe", tmp_path / "y", opener=opener
        )
    assert "network error" in str(excinfo.value)
    assert not (tmp_path / "y").exists()
    assert not list(tmp_path.glob("*.part"))


def test_download_release_asset_accepts_directory_dest(tmp_path):
    body = b"abc"
    update = check_for_update(
        "0.2.2", opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload()})
    )
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    got = download_release_asset(
        update,
        "Pushnote-Setup-0.2.3.exe",
        target_dir,
        opener=FakeOpener({"https://example.test/setup.exe": body}),
    )
    assert got == target_dir / "Pushnote-Setup-0.2.3.exe"
    assert got.read_bytes() == body


# ---------------------------------------------------------------------------
# install_update / spawn_installer
# ---------------------------------------------------------------------------


def make_update(**kwargs):
    return check_for_update(
        "0.2.2",
        opener=FakeOpener({API_LATEST_RELEASE_URL: release_payload(**kwargs)}),
    )


def test_install_update_rejects_up_to_date_and_failed_checks():
    assert install_update({"ok": True, "has_update": False}) == {
        "ok": False,
        "error": "up to date",
    }
    err = install_update({"ok": False, "error": "offline"})
    assert err["ok"] is False
    assert "offline" in err["error"]
    assert install_update({})["ok"] is False


def test_install_update_refuses_pending_release(tmp_path):
    pending = {
        "ok": True,
        "current": "0.2.2",
        "latest": "v0.2.5",
        "has_update": False,
        "pending": True,
        "release_url": f"https://github.com/{REPO}/releases/tag/v0.2.5",
        "checked_at": "2026-12-23T12:00:00-06:00",
        "assets": [
            {
                "name": "pushnote-linux-x86_64.tar.gz",
                "url": "https://example.test/linux.tar.gz",
                "size": 1,
            }
        ],
    }
    for platform in ("win32", "linux"):
        result = install_update(pending, platform=platform, localappdata=tmp_path)
        assert result == {"ok": False, "error": "release assets are not ready yet"}
    assert not (tmp_path / "pushnote").exists()


def test_install_update_refuses_missing_platform_assets(tmp_path):
    # A check result that claims an update without the platform's assets (or checksum
    # file) must not start a download.
    update = {
        "ok": True,
        "has_update": True,
        "latest": "v0.2.5",
        "assets": [
            {
                "name": "Pushnote-Setup-0.2.5.exe",
                "url": "https://example.test/setup.exe",
                "size": 1,
            }
        ],
    }
    result = install_update(update, platform="win32", localappdata=tmp_path)
    assert result["ok"] is False
    assert "not ready" in result["error"]
    assert "SHA256SUMS-windows" in result["error"]

    result = install_update(update, platform="linux", home=tmp_path, is_deb=False)
    assert result["ok"] is False
    assert "not ready" in result["error"]
    assert "pushnote-linux-x86_64.tar.gz" in result["error"]


def test_install_update_windows_downloads_verifies_and_spawns(tmp_path):
    exe = b"setup-exe-bytes"
    sums = f"{sha(exe)}  Pushnote-Setup-0.2.3.exe\n"
    update = make_update()
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": sums,
            "https://example.test/setup.exe": exe,
        }
    )
    calls = []

    def fake_popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return object()

    local = tmp_path / "LocalAppData"
    result = install_update(
        update,
        platform="win32",
        opener=opener,
        localappdata=local,
        spawner=fake_popen,
        spawn_delay=0,
    )
    assert result == {"ok": True, "installing": True, "version": "v0.2.3"}
    dest = local / "pushnote" / "updates" / "Pushnote-Setup-0.2.3.exe"
    assert dest.read_bytes() == exe
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == [
        str(dest),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
    ]
    flags = kwargs["creationflags"]
    assert flags & updater.DETACHED_PROCESS
    assert flags & updater.CREATE_NEW_PROCESS_GROUP
    assert flags & updater.CREATE_NO_WINDOW
    assert kwargs["close_fds"] is True
    assert kwargs["stdin"] is not None  # DEVNULL


def test_install_update_windows_checksum_mismatch_does_not_spawn(tmp_path):
    exe = b"tampered"
    sums = f"{'0' * 64}  Pushnote-Setup-0.2.3.exe\n"
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": sums,
            "https://example.test/setup.exe": exe,
        }
    )
    spawned = []
    result = install_update(
        make_update(),
        platform="win32",
        opener=opener,
        localappdata=tmp_path,
        spawner=lambda *a, **k: spawned.append(a),
        spawn_delay=0,
    )
    assert result["ok"] is False
    assert "checksum mismatch" in result["error"]
    assert spawned == []
    assert not list((tmp_path / "pushnote" / "updates").glob("*.exe"))


def test_install_update_windows_without_checksum_file_is_pending(tmp_path):
    exe = b"no-sums-available"
    update = make_update(
        assets=[
            {
                "name": "Pushnote-Setup-0.2.3.exe",
                "browser_download_url": "https://example.test/setup.exe",
                "size": len(exe),
            }
        ]
    )
    assert update["pending"] is True
    opener = FakeOpener({"https://example.test/setup.exe": exe})
    calls = []
    result = install_update(
        update,
        platform="win32",
        opener=opener,
        localappdata=tmp_path,
        spawner=lambda argv, **kwargs: calls.append(argv),
        spawn_delay=0,
    )
    assert result == {"ok": False, "error": "release assets are not ready yet"}
    assert calls == []
    assert opener.calls == []


def test_download_checked_without_published_checksum_file_skips_verification(tmp_path):
    # The install path only runs for a ready release, but a hand-built update with no
    # checksum asset listed still downloads unverified rather than failing.
    exe = b"no-sums-available"
    update = make_update(
        assets=[
            {
                "name": "Pushnote-Setup-0.2.3.exe",
                "browser_download_url": "https://example.test/setup.exe",
                "size": len(exe),
            }
        ]
    )
    dest = tmp_path / "setup.exe"
    got = updater._download_checked(
        update,
        "Pushnote-Setup-0.2.3.exe",
        dest,
        opener=FakeOpener({"https://example.test/setup.exe": exe}),
        timeout=updater.DEFAULT_TIMEOUT,
    )
    assert got == dest
    assert dest.read_bytes() == exe


def test_install_update_windows_missing_setup_asset(tmp_path):
    update = {
        "ok": True,
        "has_update": True,
        "latest": "v0.2.3",
        "assets": [
            {
                "name": "pushnote-windows-x86_64.zip",
                "url": "https://example.test/win.zip",
                "size": 1,
            }
        ],
    }
    result = install_update(
        update, platform="win32", localappdata=tmp_path, spawn_delay=0
    )
    assert result["ok"] is False
    assert "not ready" in result["error"]
    assert "Pushnote-Setup-0.2.3.exe" in result["error"]
    assert "SHA256SUMS-windows" in result["error"]


def test_install_update_linux_deb_downloads_and_returns_command(tmp_path):
    deb = b"deb-bytes"
    sums = f"{sha(deb)}  pushnote_0.2.3_amd64.deb\n"
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS": sums,
            "https://example.test/pushnote.deb": deb,
        }
    )
    result = install_update(
        make_update(), platform="linux", opener=opener, home=tmp_path, is_deb=True
    )
    dest = tmp_path / "Downloads" / "Pushnote" / "pushnote_0.2.3_amd64.deb"
    assert result == {
        "ok": True,
        "downloaded": True,
        "path": str(dest),
        "command": f"sudo apt install {shlex.quote(str(dest))}",
        "version": "v0.2.3",
    }
    assert dest.read_bytes() == deb


def test_install_update_linux_tarball_returns_install_hint(tmp_path):
    tarball = b"tar-gz-bytes"
    sums = f"{sha(tarball)}  pushnote-linux-x86_64.tar.gz\n"
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS": sums,
            "https://example.test/linux.tar.gz": tarball,
        }
    )
    result = install_update(
        make_update(), platform="linux", opener=opener, home=tmp_path, is_deb=False
    )
    dest = tmp_path / "Downloads" / "Pushnote" / "pushnote-linux-x86_64.tar.gz"
    assert result["ok"] is True
    assert result["downloaded"] is True
    assert result["path"] == str(dest)
    assert result["version"] == "v0.2.3"
    assert "sudo" not in result["command"]
    assert "--update" in result["command"]
    assert "--from-archive" in result["command"]
    assert str(dest) in result["command"]
    assert dest.read_bytes() == tarball


def test_install_update_checksum_asset_present_but_unavailable_is_error(tmp_path):
    # No download should happen when the release lists a checksum file that
    # cannot be read, and the destination must stay absent.
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS-windows": URLError("offline"),
            "https://example.test/SHA256SUMS": URLError("offline"),
        }
    )
    result = install_update(
        make_update(), platform="linux", opener=opener, home=tmp_path, is_deb=True
    )
    assert result["ok"] is False
    assert "checksum" in result["error"]
    assert not (tmp_path / "Downloads" / "Pushnote").exists()


def test_install_update_linux_checksum_mismatch(tmp_path):
    opener = FakeOpener(
        {
            "https://example.test/SHA256SUMS": f"{'0' * 64}  pushnote_0.2.3_amd64.deb\n",
            "https://example.test/pushnote.deb": b"deb",
        }
    )
    result = install_update(
        make_update(), platform="linux", opener=opener, home=tmp_path, is_deb=True
    )
    assert result["ok"] is False
    assert "checksum mismatch" in result["error"]
    assert not (
        tmp_path / "Downloads" / "Pushnote" / "pushnote_0.2.3_amd64.deb"
    ).exists()


def test_install_update_linux_deb_missing_asset(tmp_path):
    update = {
        "ok": True,
        "has_update": True,
        "latest": "v0.2.3",
        "assets": [
            {
                "name": "pushnote-linux-x86_64.tar.gz",
                "url": "https://example.test/linux.tar.gz",
                "size": 1,
            }
        ],
    }
    result = install_update(update, platform="linux", home=tmp_path, is_deb=True)
    assert result["ok"] is False
    assert "not ready" in result["error"]
    assert "pushnote_0.2.3_amd64.deb" in result["error"]
    assert "SHA256SUMS" in result["error"]


def test_install_update_rejects_unparsable_tag():
    update = {
        "ok": True,
        "has_update": True,
        "latest": "nightly",
        "assets": [],
    }
    result = install_update(update, platform="linux")
    assert result["ok"] is False
    assert "tag" in result["error"]


def test_spawn_installer_delay_runs_in_background():
    seen = []
    done = threading.Event()

    def fake_popen(argv, **kwargs):
        seen.append((argv, kwargs))
        done.set()
        return object()

    spawn_installer(
        "/tmp/installer.exe",
        ["/VERYSILENT"],
        platform="win32",
        delay=0.05,
        spawner=fake_popen,
    )
    assert seen == []
    assert done.wait(2.0)
    assert seen[0][0] == ["/tmp/installer.exe", "/VERYSILENT"]
    assert seen[0][1]["creationflags"] & updater.DETACHED_PROCESS


def test_spawn_installer_linux_uses_new_session():
    seen = []

    def fake_popen(argv, **kwargs):
        seen.append((argv, kwargs))
        return object()

    spawn_installer("/tmp/installer", spawner=fake_popen, platform="linux")
    argv, kwargs = seen[0]
    assert argv == ["/tmp/installer"]
    assert kwargs["start_new_session"] is True


def test_spawn_installer_never_raises_on_spawn_failure():
    def boom(argv, **kwargs):
        raise OSError("no such file")

    spawn_installer("/nope", platform="linux", spawner=boom)


def test_detect_deb_install_checks_dpkg(monkeypatch):
    from types import SimpleNamespace

    real_exists = Path.exists

    def only_opt_missing(self):
        if str(self) == "/opt/pushnote":
            return False
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", only_opt_missing)

    def fake_run(args, **kwargs):
        assert args[:2] == ["dpkg-query", "-W"]
        return SimpleNamespace(returncode=0, stdout="install ok installed")

    monkeypatch.setattr(updater.subprocess, "run", fake_run)
    assert detect_deb_install() is True

    monkeypatch.setattr(
        updater.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=1, stdout="deinstall ok config-files"
        ),
    )
    assert detect_deb_install() is False

    def missing(*a, **k):
        raise FileNotFoundError("dpkg-query")

    monkeypatch.setattr(updater.subprocess, "run", missing)
    assert detect_deb_install() is False
