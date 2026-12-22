import pytest

from pushnote.state import InvalidTransition, State, StateMachine, ToggleAction


class FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_toggle_start_stop():
    clock = FakeClock()
    sm = StateMachine(debounce_s=0.3, clock=clock)
    assert sm.state is State.IDLE

    assert sm.toggle() is ToggleAction.START
    assert sm.state is State.RECORDING

    clock.advance(0.5)
    assert sm.toggle() is ToggleAction.STOP
    assert sm.state is State.TRANSCRIBING

    sm.set(State.REVIEWING)
    clock.advance(0.5)
    assert sm.toggle() is ToggleAction.CANCEL
    assert sm.state is State.IDLE


def test_debounce_ignores_rapid_toggle():
    clock = FakeClock()
    sm = StateMachine(debounce_s=0.3, clock=clock)
    assert sm.toggle() is ToggleAction.START
    clock.advance(0.29)
    assert sm.toggle() is ToggleAction.IGNORE
    assert sm.state is State.RECORDING
    clock.advance(0.02)
    assert sm.toggle() is ToggleAction.STOP
    assert sm.state is State.TRANSCRIBING


def test_cancel_from_recording():
    clock = FakeClock()
    sm = StateMachine(debounce_s=0.0, clock=clock)
    sm.toggle()
    assert sm.state is State.RECORDING
    assert sm.cancel() is True
    assert sm.state is State.IDLE
    assert sm.cancel() is False


def test_cancel_from_reviewing():
    clock = FakeClock()
    sm = StateMachine(debounce_s=0.0, clock=clock)
    sm.toggle()
    sm.toggle()
    sm.set(State.REVIEWING)
    assert sm.cancel() is True
    assert sm.state is State.IDLE


def test_cancel_from_transcribing():
    sm = StateMachine(debounce_s=0.0)
    sm.set(State.RECORDING)
    sm.set(State.TRANSCRIBING)
    assert sm.cancel() is True
    assert sm.state is State.IDLE


def test_invalid_transitions_raise():
    sm = StateMachine()
    with pytest.raises(InvalidTransition):
        sm.set(State.REVIEWING)
    sm.set(State.RECORDING)
    with pytest.raises(InvalidTransition):
        sm.set(State.SAVING)


def test_full_cycle():
    sm = StateMachine(debounce_s=0.0)
    sm.set(State.RECORDING)
    sm.set(State.TRANSCRIBING)
    sm.set(State.REVIEWING)
    sm.set(State.SAVING)
    sm.set(State.IDLE)
    assert sm.state is State.IDLE
