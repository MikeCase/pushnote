"""Sink exports (importing this package registers built-in sinks)."""

from . import anchor as _anchor  # noqa: F401 - register built-in sink
from . import command as _command  # noqa: F401 - register built-in sink
from . import markdown as _markdown  # noqa: F401 - register built-in sink
from . import notecraft as _notecraft  # noqa: F401 - register built-in sink
from . import webhook as _webhook  # noqa: F401 - register built-in sink
from .anchor import AnchorSink
from .base import NoteSink, Receipt, SinkError
from .command import CommandSink
from .markdown import MarkdownSink
from .notecraft import NotecraftSink
from .registry import (
    _SINKS,
    available_sinks,
    create_sink,
    get_sink_spec,
    load_plugins,
    plugin_type_ids,
    register,
    sink_type_ids,
    sink_types,
)
from .webhook import WebhookSink

__all__ = [
    "AnchorSink",
    "CommandSink",
    "MarkdownSink",
    "NotecraftSink",
    "NoteSink",
    "Receipt",
    "SinkError",
    "WebhookSink",
    "_SINKS",
    "available_sinks",
    "create_sink",
    "get_sink_spec",
    "load_plugins",
    "plugin_type_ids",
    "register",
    "sink_type_ids",
    "sink_types",
]
