"""Sink exports (importing this package registers built-in sinks)."""

from . import markdown as _markdown  # noqa: F401 - register built-in sink
from .base import NoteSink, Receipt, SinkError
from .markdown import MarkdownSink
from .registry import _SINKS, available_sinks, create_sink, register

__all__ = [
    "MarkdownSink",
    "NoteSink",
    "Receipt",
    "SinkError",
    "_SINKS",
    "available_sinks",
    "create_sink",
    "register",
]
