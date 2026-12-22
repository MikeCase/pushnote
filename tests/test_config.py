import pytest

from pushnote import paths
from pushnote.config import Config, ConfigError, load_config


def test_missing_file_uses_defaults(tmp_path):
    cfg = load_config(tmp_path / "does-not-exist.toml")
    assert cfg.sink == "markdown"
    assert cfg.audio.source == ""
    assert cfg.audio.speech_threshold == 350
    assert cfg.audio.silence_hold_ms == 1500
    assert cfg.audio.max_seconds == 300
    assert cfg.audio.keep_audio is False
    assert cfg.stt.model == "large-v3-turbo"
    assert cfg.stt.device == "cuda"
    assert cfg.stt.compute_type == "float16"
    assert cfg.stt.language == "en"
    assert cfg.preview.mode == "auto"
    assert cfg.preview.timeout_s == 30
    assert cfg.preview.overlay_bin == ""
    assert cfg.sinks["markdown"]["dir"] == "~/notes/daily"
    assert cfg.enabled_sinks == ["anchor", "markdown", "notecraft"]
    assert cfg.outbox.poll_seconds == 2
    assert cfg.outbox.backoff_s == [5, 15, 60, 300, 900, 3600]


def test_parse_from_toml(tmp_path):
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

[stt]
model = "small"
device = "cpu"
compute_type = "int8"
language = "es"

[preview]
mode = "overlay"
overlay_bin = "/opt/pushnote-overlay"
timeout_s = 12.5

[sinks.markdown]
dir = "/tmp/pushnote-notes"

[sinks.fake]
prefix = "mem:"
count = 3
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
    assert cfg.stt.model == "small"
    assert cfg.stt.device == "cpu"
    assert cfg.stt.compute_type == "int8"
    assert cfg.stt.language == "es"
    assert cfg.preview.mode == "overlay"
    assert cfg.preview.overlay_bin == "/opt/pushnote-overlay"
    assert cfg.preview.timeout_s == 12.5
    assert cfg.sinks["markdown"] == {"dir": "/tmp/pushnote-notes"}
    assert cfg.sinks["fake"] == {"prefix": "mem:", "count": 3}
    assert cfg.enabled_sinks == ["anchor", "markdown", "notecraft"]
    assert cfg.path == path


def test_enabled_sinks_loaded_ordered_deduped_and_sink_appended(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'sink = "markdown"\nenabled_sinks = ["notecraft", "anchor", "notecraft"]\n',
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.enabled_sinks == ["notecraft", "anchor", "markdown"]


def test_enabled_sinks_rejects_empty_list_unknown_and_wrong_type(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('sink = "markdown"\nenabled_sinks = []\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text(
        'sink = "markdown"\nenabled_sinks = ["markdown", "nope"]\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text('sink = "markdown"\nenabled_sinks = "markdown"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_config_direct_construction_keeps_sink_enabled():
    cfg = Config(sink="anchor", enabled_sinks=["markdown"])
    assert cfg.enabled_sinks == ["markdown", "anchor"]


def test_env_override(tmp_path, monkeypatch):
    path = tmp_path / "custom.toml"
    path.write_text('[audio]\nsource = "env-source"\n', encoding="utf-8")
    monkeypatch.setenv("PUSHNOTE_CONFIG", str(path))
    assert paths.config_path() == path
    cfg = load_config()
    assert cfg.audio.source == "env-source"
    assert cfg.path == path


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


def test_outbox_section_parsed(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        "[outbox]\npoll_seconds = 0.5\nbackoff_s = [1, 2.5, 10]\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.outbox.poll_seconds == 0.5
    assert cfg.outbox.backoff_s == [1.0, 2.5, 10.0]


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
