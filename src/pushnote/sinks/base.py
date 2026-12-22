"""Sink contract: Protocol, Receipt, SinkError."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..note import Note


class SinkError(Exception):
    """Raised by a sink when a note cannot be written."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


@dataclass
class Receipt:
    id: str
    path: str | None = None
    url: str | None = None


@runtime_checkable
class NoteSink(Protocol):
    name: str

    def add_note(self, note: Note) -> Receipt: ...
