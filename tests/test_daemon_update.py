import copy
import threading
import time

from pushnote import __version__

import pytest

from pushnote import ipc
from pushnote.audio import AudioConfig
from pushnote.config import Config, config_to_dict, load_config
from pushnote.context import Context
from pushnote.daemon import Daemon


class FakeAudio:
    def __init__(self, cfg=None):
        self.cfg = cfg or AudioConfig()


class FakeStt:
    def warm(self):
        return True


class FakeNotifier:
    def popup(self, *args, **kwargs):
        pass

    def recording_indicator(self, *args, **kwargs):
        pass


def make_daemon(
    tmp_path,
    *,
    cfg=None,
    update_checker=None,
    update_installer=None,
    auto_update_check=False,
    start=False,
):
    cfg = cfg or Config(path=tmp_path / "config.toml")
    daemon = Daemon(
        cfg,
        audio=FakeAudio(cfg.audio),
        stt=FakeStt(),
        notifier=FakeNotifier(),
        snapshotter=lambda: Context(),
        socket_file=tmp_path / "run" / "pushnote.sock",
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
        update_checker=update_checker,
        update_installer=update_installer,
        auto_update_check=auto_update_check,
    )
    if start:
        daemon.start_background()
    return daemon


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def update_result(tag="v0.2.3", has_update=True, pending=False, **extra):
    result = {
        "ok": True,
        "current": __version__,
        "latest": tag,
        "has_update": has_update,
        "pending": pending,
        "release_url": f"https://github.com/MikeCase/pushnote/releases/tag/{tag}",
        "checked_at": "2026-12-23T12:00:00-06:00",
        "assets": [],
    }
    result.update(extra)
    return result


def test_status_update_is_null_before_check(tmp_path):
    daemon = make_daemon(tmp_path)
    try:
        status = daemon._handle_request({"cmd": "status"})
        assert status["ok"] is True
        assert status["update"] is None
    finally:
        daemon.stop()


def test_update_check_ipc_updates_status_and_returns_top_level_fields(tmp_path):
    calls = []

    def checker(version):
        calls.append(version)
        return update_result()

    daemon = make_daemon(
        tmp_path,
        update_checker=checker,
        update_installer=lambda update: {
            "ok": True,
            "installing": True,
            "version": update["latest"],
        },
        start=True,
    )
    sock = tmp_path / "run" / "pushnote.sock"
    try:
        resp = ipc.request("update.check", socket_file=sock, timeout=3.0, force=True)
        assert calls == [__version__]
        assert resp["ok"] is True
        assert resp["has_update"] is True
        assert resp["latest"] == "v0.2.3"
        assert resp["current"] == __version__
        assert resp["release_url"].endswith("/v0.2.3")
        assert resp["assets"] == []
        assert "checked_at" in resp

        status = ipc.request("status", socket_file=sock, timeout=3.0)
        assert status["update"] == resp

        # `force` is optional; without it the command still checks again.
        resp2 = ipc.request("update.check", socket_file=sock, timeout=3.0)
        assert resp2["ok"] is True
        assert len(calls) == 2

        install = ipc.request("update.install", socket_file=sock, timeout=3.0)
        assert install == {
            "ok": True,
            "installing": True,
            "version": "v0.2.3",
        }
    finally:
        daemon.stop()


def test_update_check_error_is_returned_and_cached(tmp_path):
    def checker(version):
        raise RuntimeError("network exploded")

    daemon = make_daemon(tmp_path, update_checker=checker)
    try:
        resp = daemon._handle_request({"cmd": "update.check"})
        assert resp["ok"] is False
        assert "network exploded" in resp["error"]
        assert resp["checked_at"]
        assert daemon._handle_request({"cmd": "status"})["update"] == resp
    finally:
        daemon.stop()


def test_update_install_uses_cached_update(tmp_path):
    checked = []

    def checker(version):
        checked.append(version)
        return update_result()

    installed = []

    def installer(update):
        installed.append(copy.deepcopy(update))
        return {
            "ok": True,
            "downloaded": True,
            "path": "/home/u/Downloads/Pushnote/pushnote_0.2.3_amd64.deb",
            "command": "sudo apt install /home/u/Downloads/Pushnote/pushnote_0.2.3_amd64.deb",
            "version": "v0.2.3",
        }

    daemon = make_daemon(tmp_path, update_checker=checker, update_installer=installer)
    try:
        daemon._handle_request({"cmd": "update.check"})
        assert len(checked) == 1
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp["ok"] is True
        assert resp["downloaded"] is True
        assert resp["version"] == "v0.2.3"
        assert "sudo apt install" in resp["command"]
        assert len(checked) == 1
        assert len(installed) == 1
        assert installed[0]["latest"] == "v0.2.3"
    finally:
        daemon.stop()


def test_update_install_cached_up_to_date_is_rejected_without_network(tmp_path):
    calls = []

    def checker(version):
        calls.append(version)
        return update_result(tag="v0.2.2", has_update=False)

    def installer(update):
        raise AssertionError("installer must not run")

    daemon = make_daemon(tmp_path, update_checker=checker, update_installer=installer)
    try:
        daemon._handle_request({"cmd": "update.check"})
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": False, "error": "up to date"}
        assert len(calls) == 1
    finally:
        daemon.stop()


def test_update_install_cached_pending_is_rejected_without_network(tmp_path):
    calls = []

    def checker(version):
        calls.append(version)
        return update_result(has_update=False, pending=True)

    def installer(update):
        raise AssertionError("installer must not run")

    daemon = make_daemon(tmp_path, update_checker=checker, update_installer=installer)
    try:
        checked = daemon._handle_request({"cmd": "update.check"})
        assert checked["pending"] is True
        assert checked["has_update"] is False
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": False, "error": "release assets are not ready yet"}
        assert len(calls) == 1

        # With no cache the fresh check reports pending too, and still refuses to install.
        daemon._update = None
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": False, "error": "release assets are not ready yet"}
        assert len(calls) == 2
    finally:
        daemon.stop()


def test_update_install_without_cache_checks_first(tmp_path):
    state = {"has_update": True}
    calls = []

    def checker(version):
        calls.append(version)
        return update_result(has_update=state["has_update"])

    wins = []

    def installer(update):
        wins.append(update["latest"])
        return {"ok": True, "installing": True, "version": "v0.2.3"}

    daemon = make_daemon(tmp_path, update_checker=checker, update_installer=installer)
    try:
        state["has_update"] = False
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": False, "error": "up to date"}
        assert len(calls) == 1
        assert wins == []

        # Cached "up to date" is rejected without another network call.
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": False, "error": "up to date"}
        assert len(calls) == 1

        # With no usable cache, a fresh check that finds an update installs.
        daemon._update = None
        state["has_update"] = True
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp == {"ok": True, "installing": True, "version": "v0.2.3"}
        assert len(calls) == 2
        assert wins == ["v0.2.3"]
    finally:
        daemon.stop()


def test_update_install_check_failure_and_installer_failure(tmp_path):
    def failing_check(version):
        return {"ok": False, "error": "offline", "checked_at": "t"}

    daemon = make_daemon(tmp_path, update_checker=failing_check)
    try:
        resp = daemon._handle_request({"cmd": "update.install"})
        assert resp["ok"] is False
        assert "offline" in resp["error"]
    finally:
        daemon.stop()

    def checker(version):
        return update_result()

    def broken_installer(update):
        raise OSError("disk full")

    daemon2 = make_daemon(
        tmp_path,
        update_checker=checker,
        update_installer=broken_installer,
    )
    try:
        daemon2._handle_request({"cmd": "update.check"})
        resp = daemon2._handle_request({"cmd": "update.install"})
        assert resp["ok"] is False
        assert "disk full" in resp["error"]
    finally:
        daemon2.stop()


def test_auto_update_check_disabled_by_default_even_with_auto_check_config(tmp_path):
    calls = []

    def checker(version):
        calls.append(version)
        return update_result()

    cfg = Config(path=tmp_path / "config.toml")
    assert cfg.updates.auto_check is True
    daemon = make_daemon(tmp_path, cfg=cfg, update_checker=checker, start=True)
    try:
        time.sleep(0.1)
        assert calls == []
        assert daemon._handle_request({"cmd": "status"})["update"] is None
    finally:
        daemon.stop()


def test_auto_update_check_runs_once_on_start_and_is_cached(tmp_path):
    called = threading.Event()
    calls = []

    def checker(version):
        calls.append(version)
        called.set()
        return update_result()

    daemon = make_daemon(
        tmp_path,
        update_checker=checker,
        auto_update_check=True,
        start=True,
    )
    try:
        assert called.wait(2.0)
        assert wait_until(
            lambda: daemon._handle_request({"cmd": "status"})["update"] is not None
        )
        status = daemon._handle_request({"cmd": "status"})
        assert status["update"]["ok"] is True
        assert status["update"]["latest"] == "v0.2.3"
        assert len(calls) == 1
    finally:
        daemon.stop()
    assert daemon._update_thread is None


def test_auto_update_check_respects_env_disable(tmp_path, monkeypatch):
    monkeypatch.setenv("PUSHNOTE_DISABLE_UPDATE_CHECK", "1")
    calls = []

    def checker(version):
        calls.append(version)
        return update_result()

    daemon = make_daemon(
        tmp_path,
        update_checker=checker,
        auto_update_check=True,
        start=True,
    )
    try:
        time.sleep(0.1)
        assert calls == []
    finally:
        daemon.stop()


def test_auto_update_check_skips_when_auto_check_false_and_starts_when_enabled(
    tmp_path,
):
    calls = []
    called = threading.Event()

    def checker(version):
        calls.append(version)
        called.set()
        return update_result()

    cfg = Config(path=tmp_path / "config.toml")
    cfg.updates.auto_check = False
    daemon = make_daemon(
        tmp_path,
        cfg=cfg,
        update_checker=checker,
        auto_update_check=True,
        start=True,
    )
    try:
        time.sleep(0.1)
        assert calls == []

        payload = config_to_dict(cfg)
        payload["updates"] = {"auto_check": True}
        resp = daemon._handle_request({"cmd": "config.set", "config": payload})
        assert resp["ok"] is True, resp
        assert called.wait(2.0)
        assert calls == [__version__]
        assert daemon.cfg.updates.auto_check is True
        persisted = load_config(tmp_path / "config.toml")
        assert persisted.updates.auto_check is True
    finally:
        daemon.stop()


def test_config_get_and_set_carry_updates_auto_check(tmp_path):
    cfg = Config(path=tmp_path / "config.toml")
    daemon = make_daemon(tmp_path, cfg=cfg)
    try:
        got = daemon._handle_request({"cmd": "config.get"})
        assert got["ok"] is True
        assert got["config"]["updates"] == {"auto_check": True}

        payload = got["config"]
        payload["updates"] = {"auto_check": False}
        resp = daemon._handle_request({"cmd": "config.set", "config": payload})
        assert resp["ok"] is True, resp
        assert resp["config"]["updates"] == {"auto_check": False}
        assert daemon.cfg.updates.auto_check is False
        assert load_config(tmp_path / "config.toml").updates.auto_check is False

        got2 = daemon._handle_request({"cmd": "config.get"})
        assert got2["config"]["updates"] == {"auto_check": False}

        # Older payloads without [updates] still validate and default true.
        legacy = copy.deepcopy(payload)
        legacy.pop("updates")
        resp2 = daemon._handle_request({"cmd": "config.set", "config": legacy})
        assert resp2["ok"] is True, resp2
        assert resp2["config"]["updates"] == {"auto_check": True}
    finally:
        daemon.stop()


def test_config_set_rejects_invalid_updates_auto_check(tmp_path):
    cfg = Config(path=tmp_path / "config.toml")
    daemon = make_daemon(tmp_path, cfg=cfg)
    try:
        payload = config_to_dict(cfg)
        payload["updates"] = {"auto_check": "sometimes"}
        resp = daemon._handle_request({"cmd": "config.set", "config": payload})
        assert resp["ok"] is False
        assert "updates.auto_check" in resp["error"]
        assert daemon.cfg.updates.auto_check is True
        assert not (tmp_path / "config.toml").exists()
    finally:
        daemon.stop()
