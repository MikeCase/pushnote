import sys

import pytest

from pushnote import paths
from pushnote.config import Config, ConfigError, config_to_dict, load_config


def test_missing_file_uses_defaults(tmp_path):
    cfg = load_config(tmp_path / "does-not-exist.toml")
    assert cfg.sink == "notecraft"
    assert cfg.audio.source == ""
    assert cfg.audio.speech_threshold == 350
    assert cfg.audio.silence_hold_ms == 1500
    assert cfg.audio.max_seconds == 300
    assert cfg.audio.keep_audio is False
    assert cfg.audio.startup_skip_s == 0.6
    assert cfg.audio.keep_dir == (
        "%LOCALAPPDATA%/pushnote/audio"
        if sys.platform == "win32"
        else "~/.local/share/pushnote/audio"
    )
    assert cfg.stt.model == "large-v3-turbo"
    assert cfg.stt.device == "cuda"
    assert cfg.stt.compute_type == "float16"
    assert cfg.stt.language == "en"
    assert cfg.preview.mode == "auto"
    assert cfg.preview.timeout_s == 30
    assert cfg.preview.overlay_bin == ""
    assert cfg.hotkey.toggle == "Meta+Alt+N"
    assert cfg.outbox.poll_seconds == 2
    assert cfg.outbox.backoff_s == [5, 15, 60, 300, 900, 3600]
    assert list(cfg.sinks) == ["notecraft", "anchor", "markdown"]
    assert cfg.sinks["notecraft"]["type"] == "notecraft"
    assert cfg.sinks["notecraft"]["label"] == "Notecraft"
    assert cfg.sinks["notecraft"]["enabled"] is True
    assert cfg.sinks["anchor"]["type"] == "anchor"
    assert cfg.sinks["anchor"]["label"] == "Anchor"
    assert cfg.sinks["anchor"]["base_url"] == "http://localhost:3240"
    assert cfg.sinks["anchor"]["timeout_s"] == 10.0
    assert cfg.sinks["markdown"]["type"] == "markdown"
    assert cfg.sinks["markdown"]["label"] == "Markdown folder"
    assert cfg.sinks["markdown"]["dir"] == "~/notes/daily"
    assert "enabled_sinks" not in config_to_dict(cfg)


def test_parse_new_schema_from_toml(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """
sink = "markdown"

[audio]
source = "alsa_input.test.mono-fallback"
speech_threshold = 500
silence_hold_ms = 2000
max_seconds = 60
keep_audio = true
keep_dir = "/tmp/keep-audio"

[stt]
model = "small"
device = "cpu"
compute_type = "int8"
language = "es"

[preview]
mode = "overlay"
overlay_bin = "/opt/pushnote-overlay"
timeout_s = 12.5

[hotkey]
toggle = "Ctrl+Alt+N"

[outbox]
poll_seconds = 0.5
backoff_s = [1, 2.5, 10]

[sinks.markdown]
type = "markdown"
label = "My Markdown"
enabled = true
dir = "/tmp/pushnote-notes"

[sinks.anchor]
type = "anchor"
label = "Work Anchor"
enabled = false
base_url = "http://anchor.example:3240"
token_file = "~/tok"
tag = "log"
timeout_s = 7
""",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.sink == "markdown"
    assert cfg.audio.source == "alsa_input.test.mono-fallback"
    assert cfg.audio.speech_threshold == 500
    assert cfg.audio.silence_hold_ms == 2000
    assert cfg.audio.max_seconds == 60
    assert cfg.audio.keep_audio is True
    assert cfg.audio.keep_dir == "/tmp/keep-audio"
    assert cfg.stt.model == "small"
    assert cfg.stt.device == "cpu"
    assert cfg.stt.compute_type == "int8"
    assert cfg.stt.language == "es"
    assert cfg.preview.mode == "overlay"
    assert cfg.preview.overlay_bin == "/opt/pushnote-overlay"
    assert cfg.preview.timeout_s == 12.5
    assert cfg.hotkey.toggle == "Ctrl+Alt+N"
    assert cfg.outbox.poll_seconds == 0.5
    assert cfg.outbox.backoff_s == [1.0, 2.5, 10.0]
    assert set(cfg.sinks) == {"markdown", "anchor"}
    assert cfg.sinks["markdown"] == {
        "type": "markdown",
        "label": "My Markdown",
        "enabled": True,
        "dir": "/tmp/pushnote-notes",
    }
    assert cfg.sinks["anchor"] == {
        "type": "anchor",
        "label": "Work Anchor",
        "enabled": False,
        "base_url": "http://anchor.example:3240",
        "token_file": "~/tok",
        "tag": "log",
        "timeout_s": 7.0,
    }
    assert cfg.path == path


def test_migration_from_old_user_format(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """
sink = "notecraft"

[audio]
source = "alsa_input.usb-Example_Mic-00.mono-fallback"

[sinks.markdown]
dir = "~/notes/daily"

[sinks.notecraft]
notebook = "Pushnote"
section = "Daily"
notebooks = ""
page_format = "cmgfm"

[sinks.anchor]
base_url = "http://localhost:3240"
token_file = "~/.config/pushnote/anchor.token"
tag = "voice"
timeout_s = 10
""",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.sink == "notecraft"
    assert cfg.hotkey.toggle == "Meta+Alt+N"
    assert cfg.sinks["notecraft"] == {
        "type": "notecraft",
        "label": "Notecraft",
        "enabled": True,
        "notebook": "Pushnote",
        "section": "Daily",
        "notebooks": "",
        "page_format": "cmgfm",
    }
    assert cfg.sinks["anchor"]["type"] == "anchor"
    assert cfg.sinks["anchor"]["label"] == "Anchor"
    assert cfg.sinks["anchor"]["enabled"] is True
    assert cfg.sinks["anchor"]["base_url"] == "http://localhost:3240"
    assert cfg.sinks["anchor"]["timeout_s"] == 10.0
    assert cfg.sinks["markdown"] == {
        "type": "markdown",
        "label": "Markdown folder",
        "enabled": True,
        "dir": "~/notes/daily",
    }


def test_migration_honours_old_enabled_sinks_and_keeps_default_enabled(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """
sink = "notecraft"
enabled_sinks = ["anchor", "notecraft"]

[sinks.markdown]
dir = "~/notes/daily"
""",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.sinks["notecraft"]["enabled"] is True
    assert cfg.sinks["anchor"]["enabled"] is True
    assert cfg.sinks["markdown"]["enabled"] is False
    assert cfg.sink == "notecraft"


def test_migration_unknown_old_block_or_type_raises(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[sinks.mystery]\nfoo = "bar"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    assert "sinks.mystery" in str(excinfo.value)
    path.write_text(
        '[sinks.x]\ntype = "nope"\nlabel = "X"\nenabled = true\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo2:
        load_config(path)
    assert "unknown sink type" in str(excinfo2.value)


def test_load_missing_type_in_new_style_block_inferred_for_builtin(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[sinks.markdown]\nlabel = "Notes"\nenabled = false\ndir = "/tmp/x"\n',
        encoding="utf-8",
    )
    cfg = load_config(path)
    # old-style block: default instances merged, markdown disabled
    assert cfg.sinks["markdown"]["type"] == "markdown"
    assert cfg.sinks["markdown"]["label"] == "Notes"
    assert cfg.sinks["markdown"]["enabled"] is False
    assert cfg.sink == "notecraft"


def test_env_override(tmp_path, monkeypatch):
    path = tmp_path / "custom.toml"
    path.write_text('[audio]\nsource = "env-source"\n', encoding="utf-8")
    monkeypatch.setenv("PUSHNOTE_CONFIG", str(path))
    assert paths.config_path() == path
    cfg = load_config()
    assert cfg.audio.source == "env-source"
    assert cfg.path == path
    assert cfg.sink == "notecraft"
    assert set(cfg.sinks) == {"notecraft", "anchor", "markdown"}


def test_invalid_toml_raises(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("[audio\nsource = ", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_bad_type_raises(tmp_path):
    path = tmp_path / "bad-type.toml"
    path.write_text("[audio]\nmax_seconds = 'soon'\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_outbox_invalid_values_raise(tmp_path):
    path = tmp_path / "bad-outbox.toml"
    path.write_text("[outbox]\npoll_seconds = 0\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text("[outbox]\nbackoff_s = []\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text("[outbox]\nbackoff_s = 'soon'\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text("[outbox]\nbackoff_s = [-1]\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
