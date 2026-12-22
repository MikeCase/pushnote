import logging
import textwrap

import pytest

from pushnote import paths
from pushnote.config import Config, ConfigError, validate_config_dict, config_to_dict
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import (
    Receipt,
    SinkError,
    create_sink,
    load_plugins,
    sink_types,
)


VALID_PLUGIN = """
from pushnote.sinks import register, Receipt, SinkError
from pathlib import Path
Path({side!r}).write_text(Path({side!r}).read_text() + "imported\\n" if Path({side!r}).exists() else "imported\\n")

@register(
    "testplug",
    label="Test Plugin",
    description="Plugin used by tests",
    fields=[
        {{"key": "target", "label": "Target", "type": "text", "default": "", "required": True}},
        {{"key": "count", "label": "Count", "type": "number", "default": 2, "required": False}},
        {{"key": "loud", "label": "Loud", "type": "bool", "default": False, "required": False}},
        {{"key": "mode", "label": "Mode", "type": "choice", "default": "a", "required": False,
          "options": [{{"value": "a", "label": "A"}}, {{"value": "b", "label": "B"}}]}},
    ],
)
class TestPlugSink:
    name = "testplug"

    def __init__(self, target="", count=2, loud=False, mode="a", **kw):
        self.target = target
        self.count = count
        self.loud = loud
        self.mode = mode
        self.kw = kw

    def add_note(self, note):
        p = __import__("pathlib").Path(self.target)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"{{note.id}}|{{note.text}}|{{self.count}}|{{self.loud}}|{{self.mode}}\\n")
        return Receipt(id=note.id, path=str(p))
"""


def test_plugin_loading_idempotent_and_callable(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    side = tmp_path / "imports.log"
    (plugins / "good.py").write_text(
        VALID_PLUGIN.format(side=str(side)), encoding="utf-8"
    )
    (plugins / "_hidden.py").write_text("raise RuntimeError('should not load')\n")
    (plugins / "notes.txt").write_text("ignored")
    monkeypatch.setenv("PUSHNOTE_PLUGINS_DIR", str(plugins))
    assert paths.plugins_dir() == plugins

    load_plugins()
    load_plugins()
    assert side.read_text(encoding="utf-8") == "imported\n"

    ids = [spec["id"] for spec in sink_types()]
    assert ids[:5] == ["markdown", "notecraft", "anchor", "command", "webhook"]
    assert "testplug" in ids
    assert ids.index("testplug") > 4
    spec = next(s for s in sink_types() if s["id"] == "testplug")
    assert spec["label"] == "Test Plugin"
    assert spec["description"] == "Plugin used by tests"
    assert [f["key"] for f in spec["fields"]] == ["target", "count", "loud", "mode"]
    assert spec["fields"][3]["options"] == [
        {"value": "a", "label": "A"},
        {"value": "b", "label": "B"},
    ]

    out = tmp_path / "out.txt"
    cfg = Config(
        sink="p",
        sinks={
            "p": {
                "type": "testplug",
                "label": "Mine",
                "enabled": True,
                "target": str(out),
                "count": 3,
                "loud": True,
                "mode": "b",
            }
        },
    )
    sink = create_sink(cfg, "p")
    assert sink.count == 3.0
    assert sink.loud is True
    assert sink.mode == "b"
    note = Note(id="n1", text="hello", context=Context())
    receipt = sink.add_note(note)
    assert receipt == Receipt(id="n1", path=str(out))
    assert out.read_text(encoding="utf-8") == "n1|hello|3.0|True|b\n"


def test_plugin_validation_via_config_schema(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    side = tmp_path / "imports.log"
    (plugins / "good.py").write_text(
        VALID_PLUGIN.format(side=str(side)), encoding="utf-8"
    )
    monkeypatch.setenv("PUSHNOTE_PLUGINS_DIR", str(plugins))
    load_plugins()
    from pushnote.config import Config as C

    raw = config_to_dict(C())
    raw["sinks"]["p"] = {
        "type": "testplug",
        "label": "Mine",
        "enabled": True,
        "target": "/tmp/x",
        "count": 4,
        "loud": False,
        "mode": "a",
    }
    cfg = validate_config_dict(raw)
    assert cfg.sinks["p"]["count"] == 4.0

    bad = config_to_dict(C())
    bad["sinks"]["p"] = {
        "type": "testplug",
        "label": "Mine",
        "enabled": True,
        "target": "",
    }
    with pytest.raises(ConfigError) as excinfo:
        validate_config_dict(bad)
    assert "sinks.p.target:" in str(excinfo.value)

    bad2 = config_to_dict(C())
    bad2["sinks"]["p"] = {
        "type": "testplug",
        "label": "Mine",
        "enabled": True,
        "target": "/tmp/x",
        "mode": "c",
    }
    with pytest.raises(ConfigError) as excinfo2:
        validate_config_dict(bad2)
    assert "sinks.p.mode:" in str(excinfo2.value)

    bad3 = config_to_dict(C())
    bad3["sinks"]["p"] = {
        "type": "testplug",
        "label": "Mine",
        "enabled": True,
        "target": "/tmp/x",
        "mystery": 1,
    }
    with pytest.raises(ConfigError) as excinfo3:
        validate_config_dict(bad3)
    assert "sinks.p.mystery:" in str(excinfo3.value)


def test_broken_plugin_is_ignored_and_logged(tmp_path, monkeypatch, caplog):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    side = tmp_path / "imports.log"
    (plugins / "a_broken.py").write_text("raise RuntimeError('kaboom')\n")
    (plugins / "b_good.py").write_text(
        VALID_PLUGIN.format(side=str(side)), encoding="utf-8"
    )
    monkeypatch.setenv("PUSHNOTE_PLUGINS_DIR", str(plugins))
    with caplog.at_level(logging.WARNING):
        load_plugins()
    assert any("a_broken.py" in rec.getMessage() for rec in caplog.records)
    assert "testplug" in [s["id"] for s in sink_types()]
    assert side.read_text(encoding="utf-8") == "imported\n"
