import os
import socket
import sys

import pytest

if sys.platform == "win32" and not os.environ.get("PUSHNOTE_IPC_PORT"):
    # Daemon IPC uses TCP loopback on Windows; give the whole test session
    # one free port so every daemon/test client agrees on it.
    _probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _probe.bind(("127.0.0.1", 0))
    os.environ["PUSHNOTE_IPC_PORT"] = str(_probe.getsockname()[1])
    _probe.close()


@pytest.fixture(autouse=True)
def _isolate_bridge_port(monkeypatch):
    # Daemon tests that don't inject a bridge get an ephemeral localhost port
    # instead of competing for the real 3947.
    monkeypatch.setenv("PUSHNOTE_BRIDGE_PORT", "0")
