import copy
import json
import subprocess
import tomllib

import pytest

from pushnote import paths
from pushnote.config import (
    Config,
    ConfigError,
    config_to_dict,
    config_to_toml,
    load_config,
    save_config,
    validate_config_dict,
)
from pushnote.probe import (
    list_audio_sources,
    parse_pactl_json,
    parse_pactl_text,
)


def base_config_dict() -> dict:
    return copy.deepcopy(config_to_dict(Config()))


def test_config_to_dict_full_schema():
    d = config_to_dict(Config())
    assert list(d) == [
        "sink",
        "enabled_sinks",
        "audio",
        "stt",
        "preview",
        "outbox",
        "sinks",
    ]
    assert d["sink"] == "markdown"
    assert d["enabled_sinks"] == ["anchor", "markdown", "notecraft"]
    assert d["audio"] == {
        "source": "",
        "speech_threshold": 350,
        "silence_hold_ms": 1500,
        "max_seconds": 300,
        "keep_audio": False,
        "startup_skip_s": 0.6,
    }
    assert d["stt"] == {
        "model": "large-v3-turbo",
        "device": "cuda",
        "compute_type": "float16",
        "language": "en",
    }
    assert d["preview"] == {"mode": "auto", "timeout_s": 30.0, "overlay_bin": ""}
    assert d["outbox"] == {
        "poll_seconds": 2.0,
        "backoff_s": [5, 15, 60, 300, 900, 3600],
    }
    assert set(d["sinks"]) == {"markdown", "notecraft", "anchor"}
    assert d["sinks"]["markdown"] == {"dir": "~/notes/daily"}
    assert d["sinks"]["notecraft"] == {
        "notebook": "Pushnote",
        "section": "Daily",
        "notebooks": "",
        "page_format": "cmgfm",
    }
    assert d["sinks"]["anchor"] == {
        "base_url": "http://localhost:3240",
        "token_file": "~/.config/pushnote/anchor.token",
        "tag": "voice",
        "timeout_s": 10.0,
    }
    assert isinstance(d["sinks"]["anchor"]["timeout_s"], float)


def test_save_config_writes_full_schema_and_roundtrips(tmp_path):
    cfg = Config(
        sink="notecraft",
        enabled_sinks=["notecraft", "anchor"],
        sinks={
            "markdown": {"dir": str(tmp_path / "daily")},
            "notecraft": {
                "notebook": "Notes",
                "section": "Log",
                "notebooks": "",
                "page_format": "html",
            },
            "anchor": {
                "base_url": "https://anchor.example:3240",
                "token_file": "~/token",
                "tag": "voice",
                "timeout_s": 5.0,
            },
        },
    )
    cfg.audio.speech_threshold = 500
    cfg.audio.source = "src-test"
    cfg.stt.device = "cpu"
    cfg.preview.mode = "none"
    cfg.preview.timeout_s = 12.5
    cfg.outbox.poll_seconds = 0.5
    cfg.outbox.backoff_s = [1.0, 2.5]

    target = tmp_path / "nested" / "config.toml"
    written = save_config(cfg, target)
    assert written == target
    assert target.is_file()
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    raw = tomllib.loads(target.read_text(encoding="utf-8"))
    assert raw["sink"] == "notecraft"
    assert raw["enabled_sinks"] == ["notecraft", "anchor"]
    assert raw["audio"]["source"] == "src-test"
    assert raw["audio"]["speech_threshold"] == 500
    assert raw["stt"]["device"] == "cpu"
    assert raw["preview"] == {
        "mode": "none",
        "timeout_s": 12.5,
        "overlay_bin": "",
    }
    assert raw["outbox"] == {"poll_seconds": 0.5, "backoff_s": [1.0, 2.5]}
    assert set(raw["sinks"]) == {"markdown", "notecraft", "anchor"}

    reloaded = load_config(target)
    assert config_to_dict(reloaded) == config_to_dict(cfg)
    # tomli-w roundtrip through the TOML writer itself
    import tomli_w

    reparsed = tomllib.loads(tomli_w.dumps(raw))
    assert reparsed == raw


def test_save_config_uses_paths_override_when_cfg_path_missing(tmp_path, monkeypatch):
    target = tmp_path / "envcfg" / "config.toml"
    monkeypatch.setenv("PUSHNOTE_CONFIG", str(target))
    assert paths.config_path() == target
    written = save_config(Config())
    assert written == target
    assert target.is_file()
    assert load_config().sink == "markdown"


def test_validate_config_dict_accepts_valid_roundtrip():
    raw = base_config_dict()
    raw["sink"] = "notecraft"
    raw["enabled_sinks"] = ["notecraft", "anchor"]
    raw["audio"]["speech_threshold"] = 0
    raw["audio"]["max_seconds"] = 1
    raw["preview"]["timeout_s"] = 0
    raw["outbox"]["backoff_s"] = [0, 2.5]
    cfg = validate_config_dict(raw, path=None)
    assert cfg.sink == "notecraft"
    assert cfg.enabled_sinks == ["notecraft", "anchor"]
    assert cfg.audio.speech_threshold == 0
    assert cfg.audio.max_seconds == 1
    assert cfg.preview.timeout_s == 0.0
    assert cfg.outbox.backoff_s == [0.0, 2.5]
    assert config_to_dict(cfg)["sinks"]["anchor"]["timeout_s"] == 10.0


def test_validate_config_dict_drops_unknown_known_sink_keys_and_keeps_extra_sinks():
    raw = base_config_dict()
    raw["sinks"]["anchor"]["mystery"] = "drop-me"
    raw["sinks"]["custom"] = {"hello": "world"}
    cfg = validate_config_dict(raw)
    assert "mystery" not in cfg.sinks["anchor"]
    assert cfg.sinks["custom"] == {"hello": "world"}
    assert config_to_dict(cfg)["sinks"]["custom"] == {"hello": "world"}


def _case(mutator):
    raw = base_config_dict()
    mutator(raw)
    return raw


@pytest.mark.parametrize(
    ("mutator", "needle"),
    [
        (lambda d: d.__setitem__("sink", "bogus"), "sink:"),
        (
            lambda d: (
                d.__setitem__("sink", "anchor")
                or d.__setitem__("enabled_sinks", ["markdown"])
            ),
            "enabled_sinks: default sink",
        ),
        (lambda d: d.__setitem__("enabled_sinks", []), "enabled_sinks:"),
        (
            lambda d: d.__setitem__("enabled_sinks", ["markdown", "bogus"]),
            "enabled_sinks:",
        ),
        (lambda d: d.__setitem__("enabled_sinks", "markdown"), "enabled_sinks:"),
        (
            lambda d: d["audio"].__setitem__("speech_threshold", -1),
            "audio.speech_threshold:",
        ),
        (
            lambda d: d["audio"].__setitem__("speech_threshold", "loud"),
            "audio.speech_threshold:",
        ),
        (
            lambda d: d["audio"].__setitem__("speech_threshold", True),
            "audio.speech_threshold:",
        ),
        (
            lambda d: d["audio"].__setitem__("silence_hold_ms", -1),
            "audio.silence_hold_ms:",
        ),
        (lambda d: d["audio"].__setitem__("max_seconds", 0), "audio.max_seconds:"),
        (lambda d: d["audio"].__setitem__("keep_audio", "yes"), "audio.keep_audio:"),
        (
            lambda d: d["audio"].__setitem__("startup_skip_s", -0.1),
            "audio.startup_skip_s:",
        ),
        (lambda d: d["audio"].__setitem__("source", 4), "audio.source:"),
        (lambda d: d["stt"].__setitem__("model", ""), "stt.model:"),
        (lambda d: d["stt"].__setitem__("device", "tpu"), "stt.device:"),
        (lambda d: d["stt"].__setitem__("compute_type", ""), "stt.compute_type:"),
        (lambda d: d["stt"].__setitem__("language", "english!"), "stt.language:"),
        (lambda d: d["preview"].__setitem__("mode", "bogus"), "preview.mode:"),
        (lambda d: d["preview"].__setitem__("timeout_s", -1), "preview.timeout_s:"),
        (lambda d: d["preview"].__setitem__("overlay_bin", 1), "preview.overlay_bin:"),
        (lambda d: d["outbox"].__setitem__("poll_seconds", 0), "outbox.poll_seconds:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", []), "outbox.backoff_s:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", [-1]), "outbox.backoff_s:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", ["soon"]), "outbox.backoff_s:"),
        (
            lambda d: d["sinks"]["markdown"].__setitem__("dir", ""),
            "sinks.markdown.dir:",
        ),
        (
            lambda d: d["sinks"]["notecraft"].__setitem__("notebook", ""),
            "sinks.notecraft.notebook:",
        ),
        (
            lambda d: d["sinks"]["notecraft"].__setitem__("section", ""),
            "sinks.notecraft.section:",
        ),
        (
            lambda d: d["sinks"]["notecraft"].__setitem__("page_format", "pdf"),
            "sinks.notecraft.page_format:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("base_url", "ftp://x"),
            "sinks.anchor.base_url:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("base_url", "not-a-url"),
            "sinks.anchor.base_url:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("token_file", ""),
            "sinks.anchor.token_file:",
        ),
        (lambda d: d["sinks"]["anchor"].__setitem__("tag", 5), "sinks.anchor.tag:"),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("timeout_s", 0),
            "sinks.anchor.timeout_s:",
        ),
        (lambda d: d.__setitem__("audio", []), "audio:"),
        (lambda d: d["sinks"].__setitem__("custom", "nope"), "sinks.custom:"),
    ],
)
def test_validate_config_dict_rejects_invalid(mutator, needle):
    raw = _case(mutator)
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict(raw)
    assert needle in str(excinfo.value)


def test_validate_config_dict_rejects_non_object():
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict([])
    assert str(excinfo.value).startswith("config:")


# ---------------------------------------------------------------------------
# audio source probe
# ---------------------------------------------------------------------------

PACTL_JSON = json.dumps(
    [
        {
            "name": "alsa_output.sink.monitor",
            "description": "Monitor of Speakers",
            "monitor_source": "alsa_output.sink",
            "properties": {"device.class": "monitor"},
        },
        {
            "name": "alsa_input.usb-mic.mono-fallback",
            "description": "USB Mic Mono",
            "monitor_source": "",
            "properties": {"device.class": "sound"},
        },
        {
            "name": "alsa_input.other",
            "description": "",
            "monitor_source": "n/a",
        },
        {"description": "no name"},
    ]
)

PACTL_TEXT = """
Source #1
\tState: SUSPENDED
\tName: alsa_output.sink.monitor
\tDescription: Monitor of Speakers
\tMonitor of Sink: alsa_output.sink
\tProperties:
\t\tdevice.class = "monitor"

Source #2
\tState: SUSPENDED
\tName: alsa_input.usb-mic.mono-fallback
\tDescription: USB Mic Mono
\tMonitor of Sink: n/a
"""


def test_parse_pactl_json_filters_monitors_and_appends_configured():
    sources = parse_pactl_json(PACTL_JSON)
    assert sources == [
        {"id": "alsa_input.usb-mic.mono-fallback", "label": "USB Mic Mono"},
        {"id": "alsa_input.other", "label": "alsa_input.other"},
    ]
    with_configured = parse_pactl_json(PACTL_JSON, "custom-source")
    assert with_configured[-1] == {"id": "custom-source", "label": "custom-source"}
    # Existing configured source is not duplicated.
    same = parse_pactl_json(PACTL_JSON, "alsa_input.other")
    assert [s["id"] for s in same].count("alsa_input.other") == 1
    # Malformed payload still yields the configured source.
    assert parse_pactl_json("not json", "cfg") == [{"id": "cfg", "label": "cfg"}]


def test_parse_pactl_text_filters_monitors():
    sources = parse_pactl_text(PACTL_TEXT)
    assert sources == [
        {"id": "alsa_input.usb-mic.mono-fallback", "label": "USB Mic Mono"}
    ]
    assert parse_pactl_text(PACTL_TEXT, "custom")[-1]["id"] == "custom"


def test_list_audio_sources_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise FileNotFoundError("pactl")

    monkeypatch.setattr(subprocess, "run", boom)
    assert list_audio_sources("configured-src") == [
        {"id": "configured-src", "label": "configured-src"}
    ]
    assert list_audio_sources("") == []
