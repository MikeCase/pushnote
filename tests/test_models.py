import logging
import threading
import time
from pathlib import Path

import pytest

from pushnote import ipc
from pushnote.config import Config, OutboxConfig, PreviewConfig
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.models import (
    SUGGESTED_MODELS,
    download_model,
    hf_hub_cache_dir,
    is_model_cached,
    model_repo_id,
    suggested_models,
)
from pushnote.stt import SttResult


def make_repo(
    hub: Path, repo: str, snapshot: str = "abc123", filename="model.bin"
) -> Path:
    repo_dir = hub / ("models--" + repo.replace("/", "--"))
    snap = repo_dir / "snapshots" / snapshot
    snap.mkdir(parents=True, exist_ok=True)
    if filename:
        (snap / filename).write_bytes(b"weights")
    return repo_dir


def test_suggested_models_includes_configured_custom():
    assert suggested_models() == SUGGESTED_MODELS
    assert suggested_models("small") == SUGGESTED_MODELS
    assert suggested_models("custom/model") == SUGGESTED_MODELS + ["custom/model"]
    assert suggested_models("") == SUGGESTED_MODELS


def test_model_repo_id_mapping_repo_and_local(tmp_path):
    assert (
        model_repo_id("large-v3-turbo")
        == "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    )
    assert model_repo_id("distil-large-v3") == "Systran/faster-distil-whisper-large-v3"
    assert model_repo_id("medium") == "Systran/faster-whisper-medium"
    assert model_repo_id("small") == "Systran/faster-whisper-small"
    assert model_repo_id("org/custom-model") == "org/custom-model"
    local = tmp_path / "localmodel"
    local.mkdir()
    assert model_repo_id(str(local)) == str(local)
    assert model_repo_id("~/some-model") == str(Path("~/some-model").expanduser())
    assert model_repo_id("") == ""


def test_is_model_cached_hf_cache_and_local_dir(tmp_path):
    hub = tmp_path / "hub"
    make_repo(hub, "Systran/faster-whisper-small")
    assert is_model_cached("small", cache_dir=hub) is True
    assert is_model_cached("Systran/faster-whisper-small", cache_dir=hub) is True
    assert is_model_cached("medium", cache_dir=hub) is False

    # Empty snapshot dir does not count as cached.
    empty_repo = hub / "models--Systran--faster-whisper-medium"
    (empty_repo / "snapshots" / "deadbeef").mkdir(parents=True)
    assert is_model_cached("medium", cache_dir=hub) is False

    # Mapped turbo repo id.
    make_repo(hub, "mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    assert is_model_cached("large-v3-turbo", cache_dir=hub) is True
    assert is_model_cached("distil-large-v3", cache_dir=hub) is False

    # Local model directory: only cached when it has files.
    local = tmp_path / "my-local-model"
    local.mkdir()
    assert is_model_cached(str(local)) is False
    (local / "model.bin").write_bytes(b"x")
    assert is_model_cached(str(local)) is True
    assert is_model_cached(str(tmp_path / "missing-local-model")) is False


def test_is_model_cached_respects_env_cache_dirs(tmp_path, monkeypatch):
    hub = tmp_path / "envhub"
    make_repo(hub, "Systran/faster-whisper-small")
    monkeypatch.setenv("HF_HUB_CACHE", str(hub))
    assert hf_hub_cache_dir() == hub
    assert is_model_cached("small") is True

    hf_home = tmp_path / "hfhome"
    hub2 = hf_home / "hub"
    make_repo(hub2, "Systran/faster-whisper-medium")
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    monkeypatch.setenv("HF_HOME", str(hf_home))
    assert hf_hub_cache_dir() == hub2
    assert is_model_cached("medium") is True
    assert is_model_cached("small") is False


def test_download_model_wrapper_injectable():
    calls = []
    progress = []

    def fake(model, cache_dir=None):
        calls.append((model, cache_dir))
        return Path("/tmp/fake-model-dir")

    result = download_model(
        "small",
        cache_dir=Path("/tmp/cache"),
        progress_callback=progress.append,
        downloader=fake,
    )
    assert result == str(Path("/tmp/fake-model-dir"))
    assert calls == [("small", str(Path("/tmp/cache")))]
    assert progress == [1.0]


def test_download_model_wrapper_handles_fallback_and_errors(caplog):
    def no_cache_kw(model):
        return "/tmp/no-cache"

    assert (
        download_model("small", cache_dir="/tmp/c", downloader=no_cache_kw)
        == "/tmp/no-cache"
    )

    def boom(model, cache_dir=None):
        raise RuntimeError("network down")

    with caplog.at_level(logging.WARNING):
        assert download_model("small", downloader=boom) is None
    assert any("network down" in rec.getMessage() for rec in caplog.records)
    assert download_model("") is None


# ---------------------------------------------------------------------------
# daemon IPC: stt.models / stt.download
# ---------------------------------------------------------------------------


class FakeStt:
    def warm(self):
        return True


class FakeNotifier:
    def popup(self, *args, **kwargs):
        pass

    def recording_indicator(self, hotkey: str = ""):
        pass

    def edit(self, *args, **kwargs):
        from pushnote.notifier import PreviewResult

        return PreviewResult("save", "")


class FakeEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.warmed = threading.Event()

    def warm(self):
        self.warmed.set()
        return True


def make_daemon(
    tmp_path,
    *,
    hub: Path,
    downloader=None,
    configured_model="large-v3-turbo",
    stt_factory=None,
):
    cfg = Config(path=tmp_path / "config.toml")
    cfg.stt.model = configured_model
    cfg.preview = PreviewConfig(mode="none", timeout_s=1.0)
    cfg.outbox = OutboxConfig(poll_seconds=60.0, backoff_s=[300.0])
    sock = tmp_path / "run" / "pushnote.sock"
    daemon = Daemon(
        cfg,
        audio=object(),
        stt=FakeStt(),
        sink=None,
        notifier=FakeNotifier(),
        snapshotter=lambda: Context(),
        socket_file=sock,
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
        debounce_s=0.01,
        stt_factory=stt_factory,
        model_cache_dir=hub,
        model_downloader=downloader,
    )
    daemon.start_background()
    return daemon, sock


def call(sock, cmd, **kwargs):
    return ipc.request(cmd, socket_file=sock, timeout=3.0, **kwargs)


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_stt_models_ipc_shape_and_custom_model(tmp_path):
    hub = tmp_path / "hub"
    make_repo(hub, "Systran/faster-whisper-small")
    daemon, sock = make_daemon(tmp_path, hub=hub, configured_model="my-custom-model")
    try:
        resp = call(sock, "stt.models")
        assert resp["ok"] is True
        ids = [m["id"] for m in resp["models"]]
        assert ids == [
            "large-v3-turbo",
            "distil-large-v3",
            "medium",
            "small",
            "my-custom-model",
        ]
        cached = {m["id"]: m["cached"] for m in resp["models"]}
        assert cached["small"] is True
        assert cached["medium"] is False
        assert cached["my-custom-model"] is False
        assert resp["job"] is None
        assert resp["download_dir"] == str(hub)
    finally:
        daemon.stop()


def test_stt_download_cached_model_returns_done_without_downloader(tmp_path):
    hub = tmp_path / "hub"
    make_repo(hub, "Systran/faster-whisper-small")
    calls = []

    def downloader(model):
        calls.append(model)
        return "/tmp/x"

    daemon, sock = make_daemon(tmp_path, hub=hub, downloader=downloader)
    try:
        resp = call(sock, "stt.download", model="small")
        assert resp["ok"] is True
        assert resp["job"] == {"model": "small", "state": "done", "error": None}
        assert calls == []
        assert call(sock, "stt.models")["job"] == resp["job"]
    finally:
        daemon.stop()


def test_stt_download_invalid_model(tmp_path):
    hub = tmp_path / "hub"
    daemon, sock = make_daemon(tmp_path, hub=hub, downloader=lambda m: None)
    try:
        for bad in (None, "", "   ", 5):
            resp = call(sock, "stt.download", model=bad)
            assert resp["ok"] is False
            assert "model:" in resp["error"]
    finally:
        daemon.stop()


def test_stt_download_background_success_swaps_engine_and_rejects_concurrent(tmp_path):
    hub = tmp_path / "hub"
    started = threading.Event()
    release = threading.Event()
    calls = []

    def downloader(model):
        calls.append(model)
        started.set()
        assert release.wait(3.0)
        make_repo(hub, "Systran/faster-whisper-medium", snapshot="new")
        return str(hub)

    created = []

    def stt_factory(cfg):
        engine = FakeEngine(cfg)
        created.append(engine)
        return engine

    daemon, sock = make_daemon(
        tmp_path,
        hub=hub,
        downloader=downloader,
        configured_model="medium",
        stt_factory=stt_factory,
    )
    try:
        old_stt = daemon.stt
        resp = call(sock, "stt.download", model="medium")
        assert resp["ok"] is True
        assert resp["job"] == {"model": "medium", "state": "downloading", "error": None}
        assert started.wait(1.0)

        # Job exists and a second download is rejected while running.
        models_resp = call(sock, "stt.models")
        assert models_resp["job"] == {
            "model": "medium",
            "state": "downloading",
            "error": None,
        }
        second = call(sock, "stt.download", model="small")
        assert second["ok"] is False
        assert "already running" in second["error"]

        release.set()
        assert wait_for(lambda: call(sock, "stt.models")["job"]["state"] == "done")
        models_resp = call(sock, "stt.models")
        assert models_resp["job"] == {
            "model": "medium",
            "state": "done",
            "error": None,
        }
        cached = {m["id"]: m["cached"] for m in models_resp["models"]}
        assert cached["medium"] is True
        assert calls == ["medium"]

        # Newly downloaded configured model gets a fresh warmed STT engine.
        assert len(created) == 1
        assert daemon.stt is created[0]
        assert daemon.stt is not old_stt
        assert created[0].cfg.model == "medium"
        assert created[0].warmed.wait(1.0)
    finally:
        release.set()
        daemon.stop()


def test_stt_download_failure_sets_error_and_allows_next_job(tmp_path, caplog):
    hub = tmp_path / "hub"
    state = {"fail": True}

    def downloader(model):
        if state["fail"]:
            raise RuntimeError("network exploded")
        return "/tmp/good"

    created = []

    def stt_factory(cfg):
        engine = FakeEngine(cfg)
        created.append(engine)
        return engine

    daemon, sock = make_daemon(
        tmp_path,
        hub=hub,
        downloader=downloader,
        configured_model="small",
        stt_factory=stt_factory,
    )
    try:
        with caplog.at_level(logging.INFO):
            resp = call(sock, "stt.download", model="small")
        assert resp["ok"] is True
        assert wait_for(lambda: call(sock, "stt.models")["job"]["state"] == "error")
        job = call(sock, "stt.models")["job"]
        assert job["model"] == "small"
        assert job["state"] == "error"
        assert "network exploded" in job["error"]
        assert created == []
        assert any(
            "model download model=small state=error" in r.getMessage()
            for r in caplog.records
        )

        # Error state does not block another download attempt.
        state["fail"] = False
        resp2 = call(sock, "stt.download", model="small")
        assert resp2["ok"] is True
        assert resp2["job"]["state"] == "downloading"
        assert wait_for(
            lambda: call(sock, "stt.models")["job"]["state"] in ("done", "error")
        )
        # Fake downloader returned a path but didn't write cache; job state done.
        assert call(sock, "stt.models")["job"]["state"] == "done"
    finally:
        daemon.stop()
