import copy
import json
import subprocess
import sys
import tomllib

import pytest

from pushnote import paths
from pushnote.config import (
    Config,
    ConfigError,
    config_to_dict,
    save_config,
    validate_config_dict,
)
from pushnote.probe import (
    list_audio_sources,
    parse_pactl_json,
    parse_pactl_text,
)


def inst(type_id, label, enabled=True, **fields):
    return {"type": type_id, "label": label, "enabled": enabled, **fields}


def base_config_dict() -> dict:
    """A multi-sink config for validation/round-trip tests (not the default)."""
    d = copy.deepcopy(config_to_dict(Config()))
    d["sink"] = "notecraft"
    d["sinks"]["notecraft"] = inst(
        "notecraft",
        "Notecraft",
        True,
        notebook="Pushnote",
        section="Daily",
        notebooks="",
        page_format="cmgfm",
    )
    d["sinks"]["anchor"] = inst(
        "anchor",
        "Anchor",
        True,
        base_url="http://localhost:3240",
        token_file="~/.config/pushnote/anchor.token",
        tag="voice",
        timeout_s=10.0,
    )
    return d


def test_config_to_dict_full_schema():
    d = config_to_dict(Config())
    assert list(d) == [
        "sink",
        "audio",
        "stt",
        "preview",
        "hotkey",
        "outbox",
        "updates",
        "sinks",
    ]
    assert "enabled_sinks" not in d
    assert d["sink"] == "markdown"
    assert d["audio"] == {
        "source": "",
        "speech_threshold": 350,
        "silence_hold_ms": 1500,
        "max_seconds": 300,
        "keep_audio": False,
        "startup_skip_s": 0.6,
        "keep_dir": (
            "%LOCALAPPDATA%/pushnote/audio"
            if sys.platform == "win32"
            else "~/.local/share/pushnote/audio"
        ),
    }
    assert d["stt"] == {
        "model": "large-v3-turbo",
        "device": "cuda",
        "compute_type": "float16",
        "language": "en",
    }
    assert d["preview"] == {
        "mode": "auto",
        "timeout_s": 30.0,
        "overlay_bin": "",
    }
    assert d["hotkey"] == {"toggle": "Meta+Alt+N"}
    assert d["outbox"] == {
        "poll_seconds": 2.0,
        "backoff_s": [5, 15, 60, 300, 900, 3600],
    }
    assert d["updates"] == {"auto_check": True}
    assert list(d["sinks"]) == ["markdown"]
    assert d["sinks"]["markdown"] == {
        "type": "markdown",
        "label": "Markdown folder",
        "enabled": True,
        "dir": "~/notes/daily",
    }


def test_save_config_writes_new_schema_and_roundtrips(tmp_path):
    cfg = Config(
        sink="notecraft",
        sinks={
            "notecraft": inst(
                "notecraft",
                "Notes",
                True,
                notebook="Notes",
                section="Log",
                notebooks="",
                page_format="html",
            ),
            "anchor": inst(
                "anchor",
                "Anchor",
                True,
                base_url="https://anchor.example:3240",
                token_file="~/token",
                tag="voice",
                timeout_s=5.0,
            ),
            "md": inst("markdown", "Daily", False, dir=str(tmp_path / "daily")),
            "hook": inst(
                "webhook",
                "Hook",
                True,
                url="https://example.test/hook",
                headers='{"Authorization":"Bearer x"}',
                timeout_s=12.5,
            ),
        },
    )
    cfg.audio.speech_threshold = 500
    cfg.audio.source = "src-test"
    cfg.audio.keep_dir = str(tmp_path / "kept-audio")
    cfg.stt.device = "cpu"
    cfg.preview.mode = "none"
    cfg.preview.timeout_s = 12.5
    cfg.hotkey.toggle = "Ctrl+Alt+N"
    cfg.outbox.poll_seconds = 0.5
    cfg.outbox.backoff_s = [1.0, 2.5]
    cfg.updates.auto_check = False

    target = tmp_path / "nested" / "config.toml"
    written = save_config(cfg, target)
    assert written == target
    if sys.platform != "win32":
        assert oct(target.stat().st_mode & 0o777) == "0o600"
    raw = tomllib.loads(target.read_text(encoding="utf-8"))
    assert "enabled_sinks" not in raw
    assert raw["sink"] == "notecraft"
    assert raw["audio"]["speech_threshold"] == 500
    assert raw["audio"]["keep_dir"] == str(tmp_path / "kept-audio")
    assert raw["stt"]["device"] == "cpu"
    assert raw["preview"] == {"mode": "none", "timeout_s": 12.5, "overlay_bin": ""}
    assert raw["hotkey"] == {"toggle": "Ctrl+Alt+N"}
    assert raw["outbox"] == {"poll_seconds": 0.5, "backoff_s": [1.0, 2.5]}
    assert raw["updates"] == {"auto_check": False}
    assert raw["sinks"]["notecraft"]["type"] == "notecraft"
    assert raw["sinks"]["notecraft"]["label"] == "Notes"
    assert raw["sinks"]["notecraft"]["enabled"] is True
    assert raw["sinks"]["notecraft"]["page_format"] == "html"
    assert raw["sinks"]["md"] == {
        "type": "markdown",
        "label": "Daily",
        "enabled": False,
        "dir": str(tmp_path / "daily"),
    }
    assert raw["sinks"]["hook"]["timeout_s"] == 12.5

    from pushnote.config import load_config

    reloaded = load_config(target)
    assert config_to_dict(reloaded) == config_to_dict(cfg)
    import tomli_w

    assert tomllib.loads(tomli_w.dumps(raw)) == raw


def test_save_config_uses_paths_override_when_cfg_path_missing(tmp_path, monkeypatch):
    target = tmp_path / "envcfg" / "config.toml"
    monkeypatch.setenv("PUSHNOTE_CONFIG", str(target))
    assert paths.config_path() == target
    written = save_config(Config())
    assert written == target
    assert target.is_file()
    raw = tomllib.loads(target.read_text(encoding="utf-8"))
    assert raw["sink"] == "markdown"
    assert list(raw["sinks"]) == ["markdown"]
    from pushnote.config import load_config

    assert load_config().sink == "markdown"


def test_add_notecraft_and_anchor_to_default_config_validate():
    from pushnote.sinks import sink_types

    raw = copy.deepcopy(config_to_dict(Config()))
    assert raw["sink"] == "markdown"
    assert list(raw["sinks"]) == ["markdown"]

    specs = {spec["id"]: spec for spec in sink_types()}
    for type_id in ("notecraft", "anchor"):
        spec = specs[type_id]
        block = {"type": type_id, "label": spec["label"], "enabled": True}
        for field_spec in spec["fields"]:
            block[field_spec["key"]] = copy.deepcopy(field_spec["default"])
        raw["sinks"][type_id] = block

    cfg = validate_config_dict(raw)
    assert cfg.sink == "markdown"
    assert cfg.sinks["notecraft"]["enabled"] is True
    assert cfg.sinks["notecraft"]["notebook"] == "Pushnote"
    assert cfg.sinks["notecraft"]["section"] == "Daily"
    assert cfg.sinks["notecraft"]["page_format"] == "cmgfm"
    assert cfg.sinks["anchor"]["enabled"] is True
    assert cfg.sinks["anchor"]["base_url"] == "http://localhost:3240"
    from pushnote.sinks.anchor import default_token_file

    assert cfg.sinks["anchor"]["token_file"] == default_token_file()
    assert cfg.sinks["anchor"]["tag"] == "voice"
    assert cfg.sinks["anchor"]["timeout_s"] == 10.0


def test_validate_config_dict_accepts_valid_roundtrip():
    raw = base_config_dict()
    raw["sink"] = "anchor"
    raw["sinks"]["anchor"]["enabled"] = True
    raw["sinks"]["anchor"]["timeout_s"] = 7
    raw["sinks"]["markdown"]["enabled"] = False
    raw["audio"]["speech_threshold"] = 0
    raw["audio"]["max_seconds"] = 1
    raw["preview"]["timeout_s"] = 0
    raw["hotkey"]["toggle"] = "Ctrl+Shift+Space"
    raw["outbox"]["backoff_s"] = [0, 2.5]
    cfg = validate_config_dict(raw, path=None)
    assert cfg.sink == "anchor"
    assert cfg.audio.speech_threshold == 0
    assert cfg.audio.max_seconds == 1
    assert cfg.preview.timeout_s == 0.0
    assert cfg.hotkey.toggle == "Ctrl+Shift+Space"
    assert cfg.outbox.backoff_s == [0.0, 2.5]
    assert cfg.sinks["anchor"]["timeout_s"] == 7.0
    assert cfg.sinks["markdown"]["enabled"] is False
    assert config_to_dict(cfg) == raw | {
        "sinks": {
            **raw["sinks"],
            "anchor": {**raw["sinks"]["anchor"], "timeout_s": 7.0},
            "markdown": {
                **raw["sinks"]["markdown"],
                "enabled": False,
            },
        },
        "outbox": {"poll_seconds": 2.0, "backoff_s": [0.0, 2.5]},
        "hotkey": {"toggle": "Ctrl+Shift+Space"},
    }


def test_validate_config_dict_updates_optional_and_preserved():
    raw = base_config_dict()
    raw.pop("updates")
    cfg = validate_config_dict(raw)
    assert cfg.updates.auto_check is True
    raw["updates"] = {"auto_check": False}
    cfg = validate_config_dict(raw)
    assert cfg.updates.auto_check is False
    assert config_to_dict(cfg)["updates"] == {"auto_check": False}


def test_validate_config_dict_accepts_custom_instance_id_and_extra_instance():
    raw = base_config_dict()
    raw["sinks"]["md_work"] = inst("markdown", "Work", True, dir="/tmp/work")
    cfg = validate_config_dict(raw)
    assert cfg.sinks["md_work"]["type"] == "markdown"
    assert cfg.sinks["md_work"]["dir"] == "/tmp/work"


def _case(mutator):
    raw = base_config_dict()
    mutator(raw)
    return raw


@pytest.mark.parametrize(
    ("mutator", "needle"),
    [
        (lambda d: d.pop("sink"), "sink:"),
        (lambda d: d.pop("sinks"), "sinks:"),
        (lambda d: d.pop("audio"), "audio:"),
        (lambda d: d.pop("stt"), "stt:"),
        (lambda d: d.pop("preview"), "preview:"),
        (lambda d: d.pop("hotkey"), "hotkey:"),
        (lambda d: d.pop("outbox"), "outbox:"),
        (lambda d: d.__setitem__("enabled_sinks", ["markdown"]), "enabled_sinks:"),
        (lambda d: d.__setitem__("mystery", 1), "mystery:"),
        (lambda d: d.__setitem__("sink", "bogus"), "sink:"),
        (lambda d: d["sinks"]["notecraft"].__setitem__("enabled", False), "sink:"),
        (lambda d: d.__setitem__("sinks", {}), "sinks:"),
        (lambda d: d.__setitem__("sinks", []), "sinks:"),
        (
            lambda d: d["sinks"].__setitem__(
                "Bad ID", inst("markdown", "X", True, dir="/tmp")
            ),
            "invalid instance id",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "a" * 42, inst("markdown", "X", True, dir="/tmp")
            ),
            "invalid instance id",
        ),
        (lambda d: d["sinks"]["anchor"].pop("type"), "sinks.anchor.type:"),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("type", "nope"),
            "sinks.anchor.type:",
        ),
        (lambda d: d["sinks"]["anchor"].pop("label"), "sinks.anchor.label:"),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("label", ""),
            "sinks.anchor.label:",
        ),
        (lambda d: d["sinks"]["anchor"].pop("enabled"), "sinks.anchor.enabled:"),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("enabled", "yes"),
            "sinks.anchor.enabled:",
        ),
        (lambda d: d["sinks"]["anchor"].__setitem__("extra", 1), "sinks.anchor.extra:"),
        (
            lambda d: d["sinks"]["markdown"].__setitem__("dir", ""),
            "sinks.markdown.dir:",
        ),
        (lambda d: d["sinks"]["markdown"].__setitem__("dir", 5), "sinks.markdown.dir:"),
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
            lambda d: d["sinks"]["notecraft"].__setitem__("page_format", 1),
            "sinks.notecraft.page_format:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("base_url", ""),
            "sinks.anchor.base_url:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("token_file", ""),
            "sinks.anchor.token_file:",
        ),
        (lambda d: d["sinks"]["anchor"].__setitem__("tag", ""), "sinks.anchor.tag:"),
        (lambda d: d["sinks"]["anchor"].__setitem__("tag", 5), "sinks.anchor.tag:"),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("timeout_s", 0),
            "sinks.anchor.timeout_s:",
        ),
        (
            lambda d: d["sinks"]["anchor"].__setitem__("timeout_s", "soon"),
            "sinks.anchor.timeout_s:",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "cmd", {"type": "command", "label": "Cmd", "enabled": True}
            ),
            "sinks.cmd.command:",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "cmd",
                {"type": "command", "label": "Cmd", "enabled": True, "command": "   "},
            ),
            "sinks.cmd.command:",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "cmd",
                {
                    "type": "command",
                    "label": "Cmd",
                    "enabled": True,
                    "command": "echo",
                    "timeout_s": -1,
                },
            ),
            "sinks.cmd.timeout_s:",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "hook", {"type": "webhook", "label": "Hook", "enabled": True}
            ),
            "sinks.hook.url:",
        ),
        (
            lambda d: d["sinks"].__setitem__(
                "hook",
                {
                    "type": "webhook",
                    "label": "Hook",
                    "enabled": True,
                    "url": "https://x.test",
                },
            ),
            None,
        ),
        (
            lambda d: d["audio"].__setitem__("speech_threshold", -1),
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
        (lambda d: d["audio"].__setitem__("keep_dir", ""), "audio.keep_dir:"),
        (lambda d: d["audio"].__setitem__("keep_dir", 5), "audio.keep_dir:"),
        (lambda d: d["stt"].__setitem__("model", ""), "stt.model:"),
        (lambda d: d["stt"].__setitem__("device", "tpu"), "stt.device:"),
        (lambda d: d["stt"].__setitem__("compute_type", ""), "stt.compute_type:"),
        (lambda d: d["stt"].__setitem__("language", "english!"), "stt.language:"),
        (lambda d: d["preview"].__setitem__("mode", "bogus"), "preview.mode:"),
        (lambda d: d["preview"].__setitem__("timeout_s", -1), "preview.timeout_s:"),
        (lambda d: d["hotkey"].__setitem__("toggle", "N"), "hotkey.toggle:"),
        (lambda d: d["hotkey"].__setitem__("toggle", "Ctrl+"), "hotkey.toggle:"),
        (lambda d: d["hotkey"].__setitem__("toggle", "Ctrl+Alt"), "hotkey.toggle:"),
        (lambda d: d["hotkey"].__setitem__("toggle", "Ctrl+Alt+Foo"), "hotkey.toggle:"),
        (lambda d: d["hotkey"].__setitem__("toggle", "Hyper+A"), "hotkey.toggle:"),
        (
            lambda d: d["hotkey"].__setitem__("toggle", "Ctrl+Alt+Shift"),
            "hotkey.toggle:",
        ),
        (lambda d: d["hotkey"].__setitem__("toggle", 5), "hotkey.toggle:"),
        (lambda d: d["outbox"].__setitem__("poll_seconds", 0), "outbox.poll_seconds:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", []), "outbox.backoff_s:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", [-1]), "outbox.backoff_s:"),
        (lambda d: d["outbox"].__setitem__("backoff_s", ["soon"]), "outbox.backoff_s:"),
        (
            lambda d: d["updates"].__setitem__("auto_check", "yes"),
            "updates.auto_check:",
        ),
        (lambda d: d.__setitem__("updates", []), "updates:"),
    ],
)
def test_validate_config_dict_rejects_invalid(mutator, needle):
    raw = _case(mutator)
    if needle is None:
        cfg = validate_config_dict(raw)
        assert "hook" in cfg.sinks
        return
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict(raw)
    assert needle in str(excinfo.value)


def test_validate_config_dict_rejects_non_object():
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict([])
    assert str(excinfo.value).startswith("config:")


def test_hotkey_valid_invalid_and_disabled():
    from pushnote.config import parse_accelerator, validate_hotkey

    assert parse_accelerator("Meta+Alt+N") == (("meta", "alt"), "N")
    assert parse_accelerator("Ctrl+Alt+N") == (("ctrl", "alt"), "N")
    assert parse_accelerator("Control+Control+Shift+F9") == (
        ("ctrl", "shift"),
        "F9",
    )
    assert parse_accelerator("Alt+/") == (("alt",), "/")
    assert parse_accelerator("super+space") == (("meta",), "Space")
    assert parse_accelerator("Win+Esc") == (("meta",), "Escape")
    for bad in (
        None,
        5,
        "",
        "N",
        "Ctrl+",
        "+A",
        "Ctrl+Alt",
        "Ctrl+Alt+Foo",
        "Ctrl+Alt+Shift",
        "Ctrl+N+Alt",
        "Hyper+A",
        "Ctrl+Alt+F25",
        "Ctrl+Space+A",
    ):
        assert parse_accelerator(bad) is None
        if isinstance(bad, str) and bad != "":
            assert validate_hotkey(bad) is not None
    assert validate_hotkey("") is None
    assert validate_hotkey("   ") is None
    for good in (
        "Meta+Alt+N",
        "Ctrl+Alt+N",
        "Shift+F9",
        "Ctrl+Shift+Space",
        "Alt+/",
        "Ctrl+Alt+PageDown",
        "Meta+F24",
    ):
        assert validate_hotkey(good) is None

    raw = base_config_dict()
    raw["hotkey"]["toggle"] = ""
    cfg = validate_config_dict(raw)
    assert cfg.hotkey.toggle == ""
    raw["hotkey"]["toggle"] = "  Ctrl+Alt+N  "
    cfg2 = validate_config_dict(raw)
    assert cfg2.hotkey.toggle == "Ctrl+Alt+N"
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict(
            base_config_dict() | {"hotkey": {"toggle": "Ctrl+Alt+Nope"}}
        )
    assert (
        "hotkey.toggle: must be a shortcut like Ctrl+Alt+N (or empty to disable)"
        in str(excinfo.value)
    )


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
    same = parse_pactl_json(PACTL_JSON, "alsa_input.other")
    assert [s["id"] for s in same].count("alsa_input.other") == 1
    assert parse_pactl_json("not json", "cfg") == [{"id": "cfg", "label": "cfg"}]


def test_parse_pactl_text_filters_monitors():
    sources = parse_pactl_text(PACTL_TEXT)
    assert sources == [
        {"id": "alsa_input.usb-mic.mono-fallback", "label": "USB Mic Mono"}
    ]
    assert parse_pactl_text(PACTL_TEXT, "custom")[-1]["id"] == "custom"


def test_list_audio_sources_never_raises(monkeypatch):
    import pushnote.probe as probe_mod

    if sys.platform == "win32":

        def no_sounddevice():
            raise ImportError("sounddevice missing")

        monkeypatch.setattr(probe_mod, "_sounddevice_module", no_sounddevice)

    def boom(*args, **kwargs):
        raise FileNotFoundError("pactl")

    monkeypatch.setattr(subprocess, "run", boom)
    assert list_audio_sources("configured-src") == [
        {"id": "configured-src", "label": "configured-src"}
    ]
    assert list_audio_sources("") == []
