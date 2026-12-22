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
)


@register("fake")
class FakeSink:
    name = "fake"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.notes: list[Note] = []

    def add_note(self, note: Note) -> Receipt:
        if self.cfg.get("fail"):
            raise SinkError(
                "fake failure", retryable=bool(self.cfg.get("retryable", True))
            )
        self.notes.append(note)
        return Receipt(id=note.id, path=f"{self.cfg.get('prefix', '')}{note.id}")


def test_registry_and_factory_instantiates_with_block():
    cfg = Config(sink="fake", sinks={"fake": {"prefix": "mem:"}})
    sink = create_sink(cfg)
    assert isinstance(sink, FakeSink)
    assert isinstance(sink, NoteSink)
    assert sink.cfg == {"prefix": "mem:"}

    note = Note(id="n1", text="hello", context=Context())
    receipt = sink.add_note(note)
    assert receipt == Receipt(id="n1", path="mem:n1")
    assert sink.notes == [note]


def test_available_sinks_includes_builtin_and_registered():
    names = available_sinks()
    assert "markdown" in names
    assert "fake" in names


def test_unknown_sink_raises_non_retryable():
    cfg = Config(sink="nope", sinks={})
    with pytest.raises(SinkError) as excinfo:
        create_sink(cfg)
    assert excinfo.value.retryable is False


def test_fake_sink_can_raise_retryable_error():
    cfg = Config(sink="fake", sinks={"fake": {"fail": True}})
    sink = create_sink(cfg)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(Note(id="n2", text="x", context=Context()))
    assert excinfo.value.retryable is True


def test_sink_error_defaults():
    err = SinkError("oops")
    assert err.retryable is True
    assert err.message == "oops"
