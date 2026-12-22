"""Sink router: lazily builds and caches sink instances per name."""

from __future__ import annotations

import threading

from .config import Config
from .note import Note
from .sinks import Receipt, SinkError, create_sink
from .sinks.base import NoteSink


class Router:
    def __init__(
        self,
        cfg: Config,
        *,
        sinks: dict[str, NoteSink] | None = None,
        factory=None,
    ):
        self.cfg = cfg
        self._factory = factory or create_sink
        self._injected: dict[str, NoteSink] = dict(sinks or {})
        self._sinks: dict[str, NoteSink] = dict(self._injected)
        self._lock = threading.Lock()

    def name(self, name: str | None = None) -> str:
        return name or self.cfg.sink

    def known_names(self) -> list[str]:
        return list(self._injected)

    def reconfigure(self, cfg: Config) -> None:
        """Swap config and drop cached sinks; in-flight deliveries keep theirs."""
        with self._lock:
            self.cfg = cfg
            self._sinks = dict(self._injected)

    def get(self, name: str | None = None) -> NoteSink:
        sink_name = self.name(name)
        with self._lock:
            existing = self._sinks.get(sink_name)
            if existing is not None:
                return existing
            try:
                sink = self._factory(self.cfg, sink_name)
            except SinkError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise SinkError(
                    f"sink {sink_name!r} unavailable: {exc}", retryable=False
                ) from exc
            self._sinks[sink_name] = sink
            return sink

    def deliver(self, note: Note, sink_name: str | None = None) -> tuple[str, Receipt]:
        name = self.name(sink_name)
        sink = self.get(name)
        return name, sink.add_note(note)
