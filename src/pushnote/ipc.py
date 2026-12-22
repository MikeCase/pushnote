"""Unix-socket JSON-lines IPC client/server helpers."""

from __future__ import annotations

import json
import socket
from pathlib import Path

from . import paths


class IpcError(Exception):
    """Raised when the daemon socket can't be reached or answers badly."""


def request(
    cmd: str,
    *,
    socket_file: Path | str | None = None,
    timeout: float = 2.0,
    **fields,
) -> dict:
    path = Path(socket_file) if socket_file is not None else paths.socket_path()
    payload = json.dumps({"cmd": cmd, **fields}) + "\n"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        sock.sendall(payload.encode("utf-8"))
        data = b""
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
            if len(data) > 2_000_000:
                break
    except FileNotFoundError as exc:
        raise IpcError(f"daemon not running (socket {path} missing)") from exc
    except ConnectionRefusedError as exc:
        raise IpcError(f"daemon not running ({path} refused connection)") from exc
    except socket.timeout as exc:
        raise IpcError(f"daemon did not respond in time ({path})") from exc
    except OSError as exc:
        raise IpcError(f"cannot reach daemon at {path}: {exc}") from exc
    finally:
        sock.close()

    if not data.strip():
        raise IpcError("empty response from daemon")
    try:
        response = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IpcError(f"invalid response from daemon: {exc}") from exc
    if not isinstance(response, dict):
        raise IpcError("invalid response from daemon: not an object")
    return response
