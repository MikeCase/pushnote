"""JSON-lines IPC client helpers.

POSIX uses the unix socket at ``paths.socket_path()``. Windows uses TCP
loopback ``127.0.0.1:3946`` (override with ``PUSHNOTE_IPC_PORT``); the wire
protocol is identical: one JSON line request -> one JSON line response -> close.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

from . import paths


class IpcError(Exception):
    """Raised when the daemon socket can't be reached or answers badly."""


def _resolve_port(port: int | str | None = None) -> int:
    if port is not None:
        try:
            value = int(port)
        except (TypeError, ValueError):
            return paths.DEFAULT_IPC_PORT
        if 0 < value < 65536:
            return value
        return paths.DEFAULT_IPC_PORT
    return paths.ipc_port()


def describe_endpoint(
    socket_file: Path | str | None = None, port: int | str | None = None
) -> str:
    """Human-readable IPC endpoint: ``tcp 127.0.0.1:3946`` or socket path."""
    if paths.is_windows():
        return f"tcp {paths.DEFAULT_IPC_HOST}:{_resolve_port(port)}"
    path = Path(socket_file) if socket_file is not None else paths.socket_path()
    return str(path)


def _read_reply(sock: socket.socket) -> bytes:
    data = b""
    while b"\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > 2_000_000:
            break
    return data


def _parse_reply(data: bytes) -> dict:
    if not data.strip():
        raise IpcError("empty response from daemon")
    try:
        response = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IpcError(f"invalid response from daemon: {exc}") from exc
    if not isinstance(response, dict):
        raise IpcError("invalid response from daemon: not an object")
    return response


def _request_tcp(payload: bytes, port: int | None, timeout: float) -> bytes:
    target_port = _resolve_port(port)
    endpoint = f"tcp {paths.DEFAULT_IPC_HOST}:{target_port}"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect((paths.DEFAULT_IPC_HOST, target_port))
        except ConnectionRefusedError as exc:
            raise IpcError(
                f"daemon not running ({endpoint} refused connection)"
            ) from exc
        except socket.timeout as exc:
            # Windows may silently drop SYNs to a closed loopback port.
            raise IpcError(
                f"daemon not running ({endpoint} did not accept connection)"
            ) from exc
        except OSError as exc:
            raise IpcError(f"cannot reach daemon at {endpoint}: {exc}") from exc
        try:
            sock.sendall(payload)
            return _read_reply(sock)
        except socket.timeout as exc:
            raise IpcError(f"daemon did not respond in time ({endpoint})") from exc
        except OSError as exc:
            raise IpcError(f"cannot reach daemon at {endpoint}: {exc}") from exc
    finally:
        sock.close()


def _request_unix(
    payload: bytes, socket_file: Path | str | None, timeout: float
) -> bytes:
    path = Path(socket_file) if socket_file is not None else paths.socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        sock.sendall(payload)
        return _read_reply(sock)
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


def request(
    cmd: str,
    *,
    socket_file: Path | str | None = None,
    timeout: float = 2.0,
    port: int | str | None = None,
    **fields,
) -> dict:
    payload = (json.dumps({"cmd": cmd, **fields}) + "\n").encode("utf-8")
    if paths.is_windows():
        data = _request_tcp(payload, port, timeout)
    else:
        data = _request_unix(payload, socket_file, timeout)
    return _parse_reply(data)
