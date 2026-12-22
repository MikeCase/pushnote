import pytest


@pytest.fixture(autouse=True)
def _isolate_bridge_port(monkeypatch):
    # Daemon tests that don't inject a bridge get an ephemeral localhost port
    # instead of competing for the real 3947.
    monkeypatch.setenv("PUSHNOTE_BRIDGE_PORT", "0")
