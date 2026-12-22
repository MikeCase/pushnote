"""Daemon state machine: idle → recording → transcribing → reviewing → saving → idle."""

from __future__ import annotations

import time
from enum import Enum
from typing import Callable


class State(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    REVIEWING = "reviewing"
    SAVING = "saving"


class ToggleAction(str, Enum):
    START = "start"
    STOP = "stop"
    CANCEL = "cancel"
    IGNORE = "ignored"


class InvalidTransition(Exception):
    """Raised when a state transition isn't allowed."""


_ALLOWED: dict[State, set[State]] = {
    State.IDLE: {State.RECORDING},
    State.RECORDING: {State.TRANSCRIBING, State.IDLE},
    State.TRANSCRIBING: {State.REVIEWING, State.IDLE},
    State.REVIEWING: {State.SAVING, State.IDLE},
    State.SAVING: {State.IDLE},
}


class StateMachine:
    def __init__(
        self, debounce_s: float = 0.3, clock: Callable[[], float] = time.monotonic
    ):
        self.state = State.IDLE
        self.debounce_s = debounce_s
        self._clock = clock
        self._last_toggle: float | None = None

    def set(self, state: State) -> None:
        if state == self.state:
            return
        if state not in _ALLOWED[self.state]:
            raise InvalidTransition(f"{self.state.value} -> {state.value}")
        self.state = state

    def force(self, state: State) -> None:
        """Recovery escape hatch; normal code uses set()."""
        self.state = state

    def toggle(self) -> ToggleAction:
        now = self._clock()
        if (
            self._last_toggle is not None
            and (now - self._last_toggle) < self.debounce_s
        ):
            return ToggleAction.IGNORE
        self._last_toggle = now

        if self.state == State.IDLE:
            self.set(State.RECORDING)
            return ToggleAction.START
        if self.state == State.RECORDING:
            self.set(State.TRANSCRIBING)
            return ToggleAction.STOP
        # transcribing / reviewing / saving: discard in-flight note
        self.set(State.IDLE)
        return ToggleAction.CANCEL

    def cancel(self) -> bool:
        """Cancel from any active state; returns True if something was active."""
        if self.state == State.IDLE:
            return False
        self.set(State.IDLE)
        return True
