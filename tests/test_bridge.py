import http.client
import json
import logging
import socket
import time

import pytest

from pushnote.bridge import BrowserBridge


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def post_tab(port, payload, header="1"):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if header is not None:
        headers["X-Pushnote-Bridge"] = header
    return request(port, "POST", "/tab", body=raw, headers=headers)


@pytest.fixture
def bridge():
    b = BrowserBridge(port=0)
    assert b.start() is True
    assert b.port > 0
    try:
        yield b
    finally:
        b.stop()


def test_health_and_valid_post(bridge):
    port = bridge.port
    status, headers, body = request(port, "GET", "/health")
    assert status == 200
    assert json.loads(body) == {"ok": True}
    assert "url" not in body.decode()
    assert "access-control-allow-origin" not in headers

    assert bridge.latest() is None
    status, headers, body = post_tab(
        port, {"url": "https://example.com/page?a=1", "title": "Example"}
    )
    assert status == 204
    assert body == b""
    assert "access-control-allow-origin" not in headers
    latest = bridge.latest()
    assert latest is not None
    assert latest["url"] == "https://example.com/page?a=1"
    assert latest["title"] == "Example"
    assert abs(latest["ts"] - time.time()) < 5

    # Health never exposes the reported URL.
    status, _, body = request(port, "GET", "/health")
    assert status == 200
    assert b"example.com" not in body

    # URL is trimmed; title is optional; returned dict is a copy.
    status, _, _ = post_tab(port, {"url": "  http://example.org/x  "})
    assert status == 204
    latest = bridge.latest()
    assert latest["url"] == "http://example.org/x"
    assert latest["title"] == ""
    latest["url"] = "mutated"
    assert bridge.latest()["url"] == "http://example.org/x"


def test_post_requires_bridge_header(bridge):
    port = bridge.port
    status, headers, _ = post_tab(port, {"url": "https://example.com"}, header=None)
    assert status == 403
    assert "access-control-allow-origin" not in headers
    assert bridge.latest() is None
    status, _, _ = post_tab(port, {"url": "https://example.com"}, header="0")
    assert status == 403
    assert bridge.latest() is None


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        {"title": "missing url"},
        {"url": 5},
        {"url": ""},
        {"url": "   "},
        {"url": "ftp://example.com/x"},
        {"url": "example.com/no-scheme"},
        {"url": "https://"},
        {"url": "https://example.com/" + "a" * 2000},
        {"url": "https://example.com", "title": 5},
        {"url": "https://example.com", "title": "x" * 501},
    ],
)
def test_bad_post_payloads_return_400(bridge, payload):
    status, _, _ = post_tab(bridge.port, payload)
    assert status == 400
    assert bridge.latest() is None


def test_post_title_and_url_bounds_accepted(bridge):
    url = "https://example.com/" + "a" * (2000 - len("https://example.com/"))
    assert len(url) == 2000
    status, _, _ = post_tab(bridge.port, {"url": url, "title": "t" * 500})
    assert status == 204
    assert bridge.latest()["url"] == url
    assert bridge.latest()["title"] == "t" * 500


def test_oversized_body_rejected(bridge):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2.0)
    try:
        conn.putrequest("POST", "/tab")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Pushnote-Bridge", "1")
        conn.putheader("Content-Length", str(64 * 1024 + 1))
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413
        resp.read()
    finally:
        conn.close()
    assert bridge.latest() is None


def test_paths_and_methods(bridge):
    port = bridge.port
    cases = [
        ("GET", "/tab", 405),
        ("POST", "/health", 405),
        ("GET", "/nope", 404),
        ("POST", "/nope", 404),
        ("PUT", "/tab", 405),
        ("DELETE", "/tab", 405),
        ("PATCH", "/tab", 405),
        ("OPTIONS", "/tab", 405),
        ("HEAD", "/health", 405),
    ]
    for method, path, expected in cases:
        status, headers, _ = request(port, method, path)
        assert status == expected, (method, path)
        assert "access-control-allow-origin" not in headers
        assert "access-control-allow-headers" not in headers


def test_requests_not_logged_at_info(bridge, caplog):
    with caplog.at_level(logging.INFO):
        request(bridge.port, "GET", "/health")
        post_tab(bridge.port, {"url": "https://example.com"})
    assert not any("POST /tab" in rec.getMessage() for rec in caplog.records)
    assert not any("GET /health" in rec.getMessage() for rec in caplog.records)


def test_port_in_use_disables_bridge_without_raising(caplog):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        b = BrowserBridge(port=port)
        with caplog.at_level(logging.WARNING):
            assert b.start() is False
        assert any("bridge disabled" in rec.getMessage() for rec in caplog.records)
        b.stop()
        b.stop()
    finally:
        holder.close()


def test_invalid_env_port_disables_bridge(monkeypatch, caplog):
    monkeypatch.setenv("PUSHNOTE_BRIDGE_PORT", "not-a-port")
    b = BrowserBridge()
    with caplog.at_level(logging.WARNING):
        assert b.start() is False
    assert any("PUSHNOTE_BRIDGE_PORT" in rec.getMessage() for rec in caplog.records)
    b.stop()


def test_env_port_override_and_ephemeral(monkeypatch):
    monkeypatch.setenv("PUSHNOTE_BRIDGE_PORT", "0")
    b = BrowserBridge()
    assert b.start() is True
    try:
        assert b.port > 0
        status, _, body = request(b.port, "GET", "/health")
        assert status == 200 and json.loads(body) == {"ok": True}
    finally:
        b.stop()
    assert b._server is None
