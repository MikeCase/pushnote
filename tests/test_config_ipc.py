import threading
import time

import pytest

from pushnote import __version__, ipc, paths
from pushnote.audio import AudioRecorder
from pushnote.config import (
    AudioConfig,
    Config,
    available_preview_modes,
    config_to_dict,
    load_config,
    save_config,
    validate_config_dict,
)
from pushnote.context import Context
from pushnote.daemon import Daemon
from pushnote.note import Note
from pushnote.sinks import anchor as anchor_mod


class FakeAudio:
    def __init__(self, cfg=None):
        self.cfg = cfg or AudioConfig()


class FakeStt:
    def warm(self):
        return True


class FakeNotifier:
    def __init__(self):
        self.popups = []

    def popup(self, message, seconds=5, title="pushnote"):
        self.popups.append(message)

    def recording_indicator(self, hotkey: str = ""):
        pass

    def edit(
        self,
        title,
        text,
        prompt="",
        cancel_event=None,
        chips=None,
        destination="",
        destinations=None,
        default_destination=None,
    ):
        from pushnote.notifier import PreviewResult

        return PreviewResult("save", text)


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
    cfg=None,
    audio=None,
    stt=None,
    notifier=None,
    stt_factory=None,
    notifier_factory=None,
    start=True,
):
    cfg = cfg or Config(path=tmp_path / "config.toml")
    audio = audio or FakeAudio(cfg.audio)
    stt = stt or FakeStt()
    notifier = notifier or FakeNotifier()
    sock = tmp_path / "run" / "pushnote.sock"
    daemon = Daemon(
        cfg,
        audio=audio,
        stt=stt,
        notifier=notifier,
        snapshotter=lambda: Context(),
        socket_file=sock,
        runtime_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
        debounce_s=0.01,
        stt_factory=stt_factory,
        notifier_factory=notifier_factory,
    )
    if start:
        daemon.start_background()
    return daemon, sock


def call(sock, cmd, **kwargs):
    return ipc.request(cmd, socket_file=sock, timeout=3.0, **kwargs)


def three_sink_config(path, sink="notecraft"):
    """Explicit multi-sink config for tests that exercise switching apps."""
    return Config(
        sink=sink,
        path=path,
        sinks={
            "notecraft": {
                "type": "notecraft",
                "label": "Notecraft",
                "enabled": True,
                "notebook": "Pushnote",
                "section": "Daily",
                "notebooks": "",
                "page_format": "cmgfm",
            },
            "anchor": {
                "type": "anchor",
                "label": "Anchor",
                "enabled": True,
                "base_url": "http://localhost:3240",
                "token_file": "~/.config/pushnote/anchor.token",
                "tag": "voice",
                "timeout_s": 10.0,
            },
            "markdown": {
                "type": "markdown",
                "label": "Markdown folder",
                "enabled": True,
                "dir": "~/notes/daily",
            },
        },
    )


def test_config_get_over_socket_returns_config_and_meta(tmp_path, monkeypatch):
    import pushnote.daemon as daemon_mod

    sources = [
        {"id": "alsa_input.test", "label": "Test Mic"},
        {"id": "other", "label": "Other"},
    ]
    monkeypatch.setattr(
        daemon_mod, "list_audio_sources", lambda configured="": list(sources)
    )
    cfg = three_sink_config(tmp_path / "config.toml")
    cfg.sinks["markdown"]["enabled"] = False
    daemon, sock = make_daemon(tmp_path, cfg=cfg)
    try:
        resp = call(sock, "config.get")
        assert resp["ok"] is True
        assert resp["config"] == config_to_dict(cfg)
        assert "enabled_sinks" not in resp["config"]
        assert resp["config"]["sink"] == "notecraft"
        assert resp["config"]["sinks"]["markdown"]["enabled"] is False
        meta = resp["meta"]
        assert meta["version"] == __version__
        assert meta["config_path"] == str(tmp_path / "config.toml")
        assert {"id": "notecraft", "label": "Notecraft"} in meta["sinks"]
        assert {"id": "markdown", "label": "Markdown folder"} in meta["sinks"]
        assert {"anchor", "markdown", "notecraft"} <= set(meta["available_sinks"])
        type_ids = [t["id"] for t in meta["sink_types"]]
        assert type_ids[:5] == [
            "markdown",
            "notecraft",
            "anchor",
            "command",
            "webhook",
        ]
        by_id = {t["id"]: t for t in meta["sink_types"]}
        assert by_id["anchor"]["fields"][0]["default"] == "http://localhost:3240"
        assert by_id["notecraft"]["fields"][3]["type"] == "choice"
        assert meta["audio_sources"] == sources
        assert meta["stt_models"] == [
            "large-v3-turbo",
            "distil-large-v3",
            "medium",
            "small",
        ]
        assert meta["stt_devices"] == ["cuda", "cpu"]
        assert meta["stt_compute_types"] == [
            "float16",
            "int8_float16",
            "int8",
            "float32",
        ]
        expected_modes = (
            ["overlay", "auto", "none"]
            if paths.is_windows()
            else ["overlay", "auto", "kdialog", "none"]
        )
        assert meta["preview_modes"] == expected_modes == available_preview_modes()
    finally:
        daemon.stop()


def test_config_set_persists_reloads_and_applies_live(tmp_path):
    config_path = tmp_path / "config.toml"
    cfg = three_sink_config(config_path)
    old_audio = AudioRecorder(cfg.audio, tmp_path / "rec")
    created_engines: list[FakeEngine] = []

    def stt_factory(stt_cfg):
        engine = FakeEngine(stt_cfg)
        created_engines.append(engine)
        return engine

    daemon, sock = make_daemon(
        tmp_path,
        cfg=cfg,
        audio=old_audio,
        stt=FakeStt(),
        stt_factory=stt_factory,
    )
    try:
        old_md = daemon.router.get("markdown")
        assert daemon._available_destinations() == [
            ("notecraft", "Notecraft"),
            ("anchor", "Anchor"),
            ("markdown", "Markdown folder"),
        ]

        payload = config_to_dict(cfg)
        payload["sink"] = "markdown"
        payload["hotkey"]["toggle"] = "Ctrl+Alt+N"
        payload["sinks"]["notecraft"]["enabled"] = False
        payload["sinks"]["markdown"]["dir"] = str(tmp_path / "new-notes")
        payload["sinks"]["markdown"]["label"] = "New Notes"
        payload["sinks"]["anchor"]["base_url"] = "https://anchor.example:3240/"
        payload["sinks"]["anchor"]["token_file"] = "~/anchor.token"
        payload["sinks"]["anchor"]["tag"] = "voice2"
        payload["sinks"]["anchor"]["timeout_s"] = 7
        payload["sinks"]["cmd"] = {
            "type": "command",
            "label": "My Command",
            "enabled": True,
            "command": "/bin/true",
            "timeout_s": 3,
        }
        payload["audio"] = {
            "source": "new-source",
            "speech_threshold": 999,
            "silence_hold_ms": 222,
            "max_seconds": 120,
            "keep_audio": True,
            "startup_skip_s": 0.1,
            "keep_dir": str(tmp_path / "kept"),
        }
        payload["stt"] = {
            "model": "small",
            "device": "cpu",
            "compute_type": "int8",
            "language": "es",
        }
        payload["preview"] = {
            "mode": "none",
            "timeout_s": 12.5,
            "overlay_bin": "",
        }
        payload["outbox"] = {"poll_seconds": 0.5, "backoff_s": [1, 2.5]}

        resp = call(sock, "config.set", config=payload)
        assert resp["ok"] is True, resp
        expected = config_to_dict(validate_config_dict(payload))
        assert resp["config"] == expected
        assert resp["applied"]["sink"] == "markdown"
        assert resp["applied"]["enabled_sinks"] == [
            "anchor",
            "markdown",
            "cmd",
        ]
        assert resp["applied"]["stt_restarted"] is True
        assert resp["applied"]["outbox"] == {
            "poll_seconds": 0.5,
            "backoff_s": [1.0, 2.5],
        }

        assert config_path.is_file()
        persisted = load_config(config_path)
        assert config_to_dict(persisted) == expected
        assert persisted.sink == "markdown"
        assert persisted.sinks["anchor"]["base_url"] == "https://anchor.example:3240"
        assert persisted.sinks["cmd"]["type"] == "command"

        got = call(sock, "config.get")
        assert got["ok"] and got["config"] == expected
        assert got["meta"]["config_path"] == str(config_path)

        assert daemon.cfg.sink == "markdown"
        assert daemon.cfg.hotkey.toggle == "Ctrl+Alt+N"
        assert daemon.cfg.audio.speech_threshold == 999
        assert daemon.cfg.audio.keep_dir == str(tmp_path / "kept")
        assert isinstance(daemon.audio, AudioRecorder)
        assert daemon.audio is not old_audio
        assert daemon.audio.cfg.source == "new-source"
        assert "--target=new-source" in daemon.audio.command()
        assert daemon.notifier.mode == "none"
        assert daemon.notifier.timeout_s == 12.5
        assert daemon.outbox_poll_s == 0.5
        assert daemon.outbox.backoff_s == (1.0, 2.5)
        note = Note(id="cfg-note", text="x", context=Context())
        eid = daemon.outbox.enqueue(note, "markdown", now=100.0)
        daemon.outbox.mark_retryable(eid, "down", now=100.0)
        assert daemon.outbox.get(eid).next_attempt_at == 101.0
        assert len(created_engines) == 1
        assert daemon.stt is created_engines[0]
        assert created_engines[0].cfg.model == "small"
        assert created_engines[0].cfg.device == "cpu"
        assert created_engines[0].warmed.wait(1.0)
        new_md = daemon.router.get("markdown")
        assert new_md is not old_md
        assert new_md.dir == tmp_path / "new-notes"
        assert daemon._available_destinations() == [
            ("markdown", "New Notes"),
            ("anchor", "Anchor"),
            ("cmd", "My Command"),
        ]
    finally:
        daemon.stop()


def test_config_set_invalid_leaves_file_and_runtime_untouched(tmp_path):
    config_path = tmp_path / "config.toml"
    cfg = three_sink_config(config_path)
    save_config(cfg, config_path)
    original_text = config_path.read_text(encoding="utf-8")
    daemon, sock = make_daemon(tmp_path, cfg=cfg)
    try:
        bad = config_to_dict(cfg)
        bad["audio"]["max_seconds"] = 0
        resp = call(sock, "config.set", config=bad)
        assert resp["ok"] is False
        assert "audio.max_seconds:" in resp["error"]
        assert config_path.read_text(encoding="utf-8") == original_text
        assert daemon.cfg.sink == "notecraft"
        assert daemon.cfg.audio.max_seconds == 300

        bad2 = config_to_dict(cfg)
        bad2["sink"] = "anchor"
        bad2["sinks"]["anchor"]["enabled"] = False
        resp2 = call(sock, "config.set", config=bad2)
        assert resp2["ok"] is False
        assert "sink:" in resp2["error"] and "not enabled" in resp2["error"]
        assert config_path.read_text(encoding="utf-8") == original_text

        bad3 = config_to_dict(cfg)
        bad3["sinks"]["cmd"] = {
            "type": "command",
            "label": "Cmd",
            "enabled": True,
            "command": "",
        }
        resp3 = call(sock, "config.set", config=bad3)
        assert resp3["ok"] is False
        assert "sinks.cmd.command:" in resp3["error"]
        assert config_path.read_text(encoding="utf-8") == original_text

        resp4 = call(sock, "config.set")
        assert resp4["ok"] is False
        assert "config:" in resp4["error"]
        assert config_path.read_text(encoding="utf-8") == original_text
    finally:
        daemon.stop()


def test_config_set_write_failure_is_reported_and_not_applied(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    cfg = three_sink_config(config_path)
    daemon, sock = make_daemon(tmp_path, cfg=cfg)
    try:
        import pushnote.daemon as daemon_mod

        def fail_save(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(daemon_mod, "save_config", fail_save)
        payload = config_to_dict(cfg)
        payload["sink"] = "anchor"
        resp = call(sock, "config.set", config=payload)
        assert resp["ok"] is False
        assert "config_path:" in resp["error"]
        assert daemon.cfg.sink == "notecraft"
        assert not config_path.exists()
    finally:
        daemon.stop()


def test_enabled_instances_filter_destination_options_default_first(tmp_path):
    cfg = three_sink_config(tmp_path / "config.toml")
    cfg.sinks["anchor"]["enabled"] = False
    daemon, _sock = make_daemon(tmp_path, cfg=cfg, start=False)
    try:
        assert daemon._available_destinations() == [
            ("notecraft", "Notecraft"),
            ("markdown", "Markdown folder"),
        ]
        payload = config_to_dict(cfg)
        payload["sink"] = "anchor"
        payload["sinks"]["notecraft"]["enabled"] = False
        payload["sinks"]["anchor"]["enabled"] = True
        payload["sinks"]["anchor"]["label"] = "Home Anchor"
        resp = daemon._handle_config_set({"config": payload})
        assert resp["ok"] is True
        assert daemon._available_destinations() == [
            ("anchor", "Home Anchor"),
            ("markdown", "Markdown folder"),
        ]
    finally:
        daemon.stop()


def test_add_notecraft_and_anchor_to_default_config_via_config_set(tmp_path):
    cfg = Config(path=tmp_path / "config.toml")
    assert cfg.sink == "markdown"
    assert list(cfg.sinks) == ["markdown"]
    daemon, sock = make_daemon(tmp_path, cfg=cfg)
    try:
        got = call(sock, "config.get")
        assert got["ok"] is True, got
        payload = got["config"]
        assert payload["sink"] == "markdown"
        assert list(payload["sinks"]) == ["markdown"]

        types = {spec["id"]: spec for spec in got["meta"]["sink_types"]}
        for type_id in ("notecraft", "anchor"):
            spec = types[type_id]
            payload["sinks"][type_id] = {
                "type": type_id,
                "label": spec["label"],
                "enabled": True,
                **{
                    field_spec["key"]: field_spec["default"]
                    for field_spec in spec["fields"]
                },
            }

        resp = call(sock, "config.set", config=payload)
        assert resp["ok"] is True, resp
        assert resp["config"]["sink"] == "markdown"
        for type_id in ("notecraft", "anchor"):
            assert resp["config"]["sinks"][type_id]["enabled"] is True
        assert resp["config"]["sinks"]["notecraft"]["notebook"] == "Pushnote"
        assert resp["config"]["sinks"]["notecraft"]["section"] == "Daily"
        assert resp["config"]["sinks"]["notecraft"]["page_format"] == "cmgfm"
        assert resp["config"]["sinks"]["anchor"]["base_url"] == "http://localhost:3240"
        assert (
            resp["config"]["sinks"]["anchor"]["token_file"]
            == anchor_mod.default_token_file()
        )
        assert resp["config"]["sinks"]["anchor"]["tag"] == "voice"
        assert resp["config"]["sinks"]["anchor"]["timeout_s"] == 10.0
        assert set(resp["applied"]["enabled_sinks"]) == {
            "markdown",
            "notecraft",
            "anchor",
        }
        persisted = load_config(tmp_path / "config.toml")
        assert persisted.sink == "markdown"
        assert list(persisted.sinks) == ["markdown", "notecraft", "anchor"]
        assert persisted.sinks["notecraft"]["enabled"] is True
        assert persisted.sinks["anchor"]["enabled"] is True
    finally:
        daemon.stop()
