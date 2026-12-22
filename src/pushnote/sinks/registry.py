"""Tiny sink registry + factory (DESIGN §7)."""

from __future__ import annotations

from typing import Callable, TypeVar

from .base import NoteSink, SinkError

_SINKS: dict[str, type] = {}

T = TypeVar("T", bound=type)


def register(name: str) -> Callable[[T], T]:
    def deco(cls: T) -> T:
        _SINKS[name] = cls
        return cls

    return deco


def available_sinks() -> list[str]:
    return sorted(_SINKS)


def create_sink(cfg, name: str | None = None) -> NoteSink:
    """Instantiate a sink with its own per-sink config block.

    ``name`` defaults to ``cfg.sink``; an explicit name allows the router to
    build a per-note destination override later.
    """
    from . import anchor as _anchor  # noqa: F401 - ensure built-ins are registered
    from . import markdown as _markdown  # noqa: F401 - ensure built-ins are registered
    from . import notecraft as _notecraft  # noqa: F401 - ensure built-ins are registered

    sink_name = name or cfg.sink
    try:
        cls = _SINKS[sink_name]
    except KeyError as exc:
        raise SinkError(
            f"unknown sink {sink_name!r}; available: {', '.join(available_sinks()) or '(none)'}",
            retryable=False,
        ) from exc
    block = cfg.sinks.get(sink_name, {})
    return cls(block)
