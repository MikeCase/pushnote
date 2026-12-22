import pytest

from pushnote.config import Config
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import (
    NoteSink,
    Receipt,
    SinkError,
    available_sinks,
    create_sink,
    register,
    sink_types,
)


def inst(type_id="fake", label="Fake", enabled=True, **fields):
    return {"type": type_id, "label": label, "enabled": enabled, **fields}


@register(
    "fake",
    label="Fake",
    description="Test sink",
    fields=[
        {
            "key": "prefix",
            "label": "Prefix",
            "type": "text",
            "default": "mem:",
            "required": False,
        },
        {
            "key": "fail",
            "label": "Fail",
            "type": "bool",
            "default": False,
            "required": False,
        },
        {
            "key": "retryable",
            "label": "Retryable",
            "type": "bool",
            "default": True,
            "required": False,
        },
    ],
)
class FakeSink:
    name = "fake"

    def __init__(self, prefix="mem:", fail=False, retryable=True, **kwargs):
        self.prefix = prefix
        self.fail = fail
        self.retryable = retryable
        self.kwargs = kwargs
        self.notes: list[Note] = []

    def add_note(self, note: Note) -> Receipt:
        if self.fail:
            raise SinkError("fake failure", retryable=self.retryable)
        self.notes.append(note)
        return Receipt(id=note.id, path=f"{self.prefix}{note.id}")


def test_registry_and_factory_instantiates_instance_fields():
    cfg = Config(
        sink="fake",
        sinks={"fake": inst(prefix="mem:", fail=False, retryable=True)},
    )
    sink = create_sink(cfg)
    assert isinstance(sink, FakeSink)
    assert isinstance(sink, NoteSink)
    assert sink.prefix == "mem:"
    assert sink.fail is False

    note = Note(id="n1", text="hello", context=Context())
    receipt = sink.add_note(note)
    assert receipt == Receipt(id="n1", path="mem:n1")
    assert sink.notes == [note]


def test_builtin_sink_types_spec_order_and_fields():
    types = sink_types()
    ids = [t["id"] for t in types]
    assert ids[:5] == ["markdown", "notecraft", "anchor", "command", "webhook"]
    assert ids.index("fake") > ids.index("webhook")
    by_id = {t["id"]: t for t in types}
    assert by_id["markdown"]["label"] == "Markdown / Obsidian folder"
    assert [f["key"] for f in by_id["markdown"]["fields"]] == ["dir"]
    assert [f["key"] for f in by_id["notecraft"]["fields"]] == [
        "notebook",
        "section",
        "notebooks",
        "page_format",
    ]
    pf = by_id["notecraft"]["fields"][3]
    assert pf["type"] == "choice"
    assert [o["value"] for o in pf["options"]] == ["cmgfm", "html", ""]
    assert [f["key"] for f in by_id["anchor"]["fields"]] == [
        "base_url",
        "token_file",
        "tag",
        "timeout_s",
    ]
    assert by_id["anchor"]["fields"][0]["default"] == "http://localhost:3240"
    assert [f["key"] for f in by_id["command"]["fields"]] == ["command", "timeout_s"]
    assert by_id["command"]["fields"][1]["type"] == "number"
    assert [f["key"] for f in by_id["webhook"]["fields"]] == [
        "url",
        "headers",
        "timeout_s",
    ]


def test_multi_instance_factory(tmp_path):
    cfg = Config(
        sink="md1",
        sinks={
            "md1": inst("markdown", "Work", True, dir=str(tmp_path / "work")),
            "md2": inst("markdown", "Personal", True, dir=str(tmp_path / "home")),
        },
    )
    a = create_sink(cfg, "md1")
    b = create_sink(cfg, "md2")
    assert a.dir == tmp_path / "work"
    assert b.dir == tmp_path / "home"
    assert a is not b
    assert create_sink(cfg).dir == tmp_path / "work"


def test_available_sinks_includes_builtin_and_registered():
    names = available_sinks()
    for name in ("markdown", "notecraft", "anchor", "command", "webhook", "fake"):
        assert name in names


def test_unknown_instance_raises_non_retryable():
    cfg = Config(sink="nope", sinks={"fake": inst()})
    with pytest.raises(SinkError) as excinfo:
        create_sink(cfg)
    assert excinfo.value.retryable is False
    assert "unknown sink instance" in excinfo.value.message


def test_unknown_type_raises_non_retryable():
    cfg = Config(sink="x", sinks={"x": inst("nope")})
    with pytest.raises(SinkError) as excinfo:
        create_sink(cfg)
    assert excinfo.value.retryable is False
    assert "unknown sink type" in excinfo.value.message


def test_fake_sink_can_raise_retryable_error():
    cfg = Config(sink="fake", sinks={"fake": inst(fail=True, retryable=True)})
    sink = create_sink(cfg)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(Note(id="n2", text="x", context=Context()))
    assert excinfo.value.retryable is True


def test_sink_error_defaults():
    err = SinkError("oops")
    assert err.retryable is True
    assert err.message == "oops"


def test_create_sink_with_explicit_instance(tmp_path):
    cfg = Config(
        sink="fake",
        sinks={
            "md": inst("markdown", "Notes", True, dir=str(tmp_path / "notes")),
            "fake": inst(),
        },
    )
    sink = create_sink(cfg, "md")
    from pushnote.sinks import MarkdownSink

    assert isinstance(sink, MarkdownSink)
    assert sink.dir == tmp_path / "notes"


def test_router_caches_sink_and_delivers():
    from pushnote.router import Router

    cfg = Config(sink="fake", sinks={"fake": inst(prefix="mem:")})
    router = Router(cfg)
    first = router.get()
    assert isinstance(first, FakeSink)
    assert router.get() is first
    assert router.get("fake") is first
    note = Note(id="r1", text="hi", context=Context())
    name, receipt = router.deliver(note)
    assert name == "fake"
    assert receipt == Receipt(id="r1", path="mem:r1")
    assert first.notes == [note]


def test_router_bad_sink_raises_non_retryable():
    from pushnote.router import Router

    router = Router(Config(sink="nope", sinks={"fake": inst()}))
    with pytest.raises(SinkError) as excinfo:
        router.deliver(Note(id="x", text="x", context=Context()))
    assert excinfo.value.retryable is False
