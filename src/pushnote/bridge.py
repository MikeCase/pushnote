"""Localhost HTTP bridge for a browser extension to report the active tab."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import paths

log = logging.getLogger("pushnote.bridge")


class _BridgeHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that never shares its port with another listener."""

    allow_reuse_address = not paths.is_windows()

    def server_bind(self) -> None:
        if paths.is_windows() and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


DEFAULT_PORT = 3947
MAX_BODY = 64 * 1024
MAX_URL = 2000
MAX_TITLE = 500
BRIDGE_HEADER = "X-Pushnote-Bridge"


class BrowserBridge:
    """Stores the latest browser tab URL/title posted by the extension."""

    def __init__(self, port: int | None = None, host: str = "127.0.0.1"):
        self.host = host
        self._configured = True
        self._latest: dict | None = None
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        if port is None:
            raw = os.environ.get("PUSHNOTE_BRIDGE_PORT", "").strip()
            if raw:
                try:
                    port = int(raw)
                except ValueError:
                    log.warning(
                        "invalid PUSHNOTE_BRIDGE_PORT %r; browser bridge disabled", raw
                    )
                    self._configured = False
                    port = 0
            else:
                port = DEFAULT_PORT
        try:
            port_int = int(port)
        except (TypeError, ValueError):
            log.warning("invalid browser bridge port %r; bridge disabled", port)
            self._configured = False
            port_int = 0
        if port_int < 0 or port_int > 65535:
            log.warning("browser bridge port out of range: %r; bridge disabled", port)
            self._configured = False
            port_int = 0
        self.port = port_int

    def latest(self) -> dict | None:
        with self._lock:
            return dict(self._latest) if self._latest is not None else None

    def update(self, url: str, title: str = "") -> None:
        with self._lock:
            self._latest = {
                "url": url,
                "title": title or "",
                "ts": time.time(),
            }

    def start(self) -> bool:
        if not self._configured:
            return False
        if self._server is not None:
            return True
        try:
            server = _BridgeHTTPServer((self.host, self.port), _make_handler(self))
        except OSError as exc:
            log.warning(
                "browser bridge could not bind %s:%s (%s); bridge disabled",
                self.host,
                self.port,
                exc,
            )
            self._configured = False
            return False
        server.daemon_threads = True
        self._server = server
        try:
            self.port = int(server.server_address[1])
        except (IndexError, TypeError, ValueError):
            pass
        thread = threading.Thread(
            target=self._serve_loop,
            args=(server,),
            name="pushnote-bridge",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        log.info("browser bridge listening on %s:%s", self.host, self.port)
        return True

    def _serve_loop(self, server: ThreadingHTTPServer) -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        except Exception as exc:  # noqa: BLE001
            log.debug("browser bridge server stopped: %s", exc)

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)


def _make_handler(bridge: BrowserBridge):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PushnoteBridge/1"
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):  # noqa: A003
            log.debug("bridge: " + fmt, *args)

        def _send(self, status: int, body: bytes | None = None, content_type=None):
            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            if body is not None:
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if body is not None:
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        def _no_body(self, status: int):
            self._send(status)

        def _json(self, status: int, payload: dict):
            data = json.dumps(payload).encode("utf-8")
            self._send(status, data, "application/json")

        def do_GET(self):  # noqa: N802
            if urlsplit(self.path).path == "/health":
                self._json(200, {"ok": True})
            elif urlsplit(self.path).path == "/tab":
                self._no_body(405)
            else:
                self._no_body(404)

        def do_POST(self):  # noqa: N802
            if urlsplit(self.path).path != "/tab":
                if urlsplit(self.path).path == "/health":
                    self._no_body(405)
                else:
                    self._no_body(404)
                return
            if self.headers.get(BRIDGE_HEADER, "").strip() != "1":
                self._no_body(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                self._no_body(400)
                return
            if length < 0:
                self._no_body(400)
                return
            if length > MAX_BODY:
                self._no_body(413)
                return
            raw = self.rfile.read(length) if length else b""
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._no_body(400)
                return
            if not isinstance(data, dict):
                self._no_body(400)
                return
            url = data.get("url")
            if not isinstance(url, str):
                self._no_body(400)
                return
            url = url.strip()
            if not url or len(url) > MAX_URL:
                self._no_body(400)
                return
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                self._no_body(400)
                return
            title_raw = data.get("title", "")
            if title_raw is None:
                title_raw = ""
            if not isinstance(title_raw, str):
                self._no_body(400)
                return
            title = title_raw.strip()
            if len(title) > MAX_TITLE:
                self._no_body(400)
                return
            bridge.update(url, title)
            self._no_body(204)

        def _method_not_allowed(self):
            self._no_body(405)

        do_PUT = _method_not_allowed  # noqa: N815
        do_DELETE = _method_not_allowed  # noqa: N815
        do_PATCH = _method_not_allowed  # noqa: N815
        do_HEAD = _method_not_allowed  # noqa: N815
        do_OPTIONS = _method_not_allowed  # noqa: N815

    return Handler
