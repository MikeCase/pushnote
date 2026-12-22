"""Webhook sink: POST the note JSON to a URL (stdlib urllib)."""

from __future__ import annotations

import json
import logging
import socket
from urllib.parse import urlsplit

from ..note import Note
from .anchor import HttpResult, TransportError, _urllib_requester
from .base import Receipt, SinkError
from .payload import note_payload
from .registry import register

log = logging.getLogger("pushnote.sinks.webhook")

DEFAULT_TIMEOUT_S = 10.0


def _parse_headers(raw: object) -> dict[str, str]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise SinkError(
                "webhook sink: headers must be a JSON object", retryable=False
            ) from exc
    else:
        raise SinkError("webhook sink: headers must be a JSON object", retryable=False)
    if not isinstance(data, dict):
        raise SinkError("webhook sink: headers must be a JSON object", retryable=False)
    headers: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key.strip():
            raise SinkError(
                "webhook sink: header names must be non-empty strings",
                retryable=False,
            )
        if isinstance(value, (dict, list)) or value is None:
            raise SinkError(
                f"webhook sink: invalid value for header {key!r}",
                retryable=False,
            )
        headers[key] = str(value)
    return headers


@register(
    "webhook",
    label="Webhook",
    description=(
        "POST the note JSON to a URL (Google Apps Script, n8n, your own server)."
    ),
    fields=[
        {
            "key": "url",
            "label": "URL",
            "type": "text",
            "default": "",
            "required": True,
        },
        {
            "key": "headers",
            "label": "Headers (JSON, optional)",
            "type": "text",
            "default": "",
            "required": False,
            "hint": '{"Authorization":"Bearer ..."}',
        },
        {
            "key": "timeout_s",
            "label": "Timeout (s)",
            "type": "number",
            "default": 10,
            "required": False,
        },
    ],
)
class WebhookSink:
    name = "webhook"

    def __init__(
        self,
        url: str = "",
        headers: str | dict | None = "",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        *,
        requester=None,
    ):
        if isinstance(url, dict):
            block = url
            url = block.get("url", "")
            headers = block.get("headers", "")
            timeout_s = block.get("timeout_s", DEFAULT_TIMEOUT_S)
        self.url = str(url or "").strip()
        parsed = urlsplit(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise SinkError("webhook sink: url must be an http(s) URL", retryable=False)
        self.headers = _parse_headers(headers)
        try:
            self.timeout_s = float(timeout_s)
        except (TypeError, ValueError) as exc:
            raise SinkError(
                f"webhook sink: invalid timeout_s {timeout_s!r}", retryable=False
            ) from exc
        if self.timeout_s <= 0:
            raise SinkError(
                f"webhook sink: invalid timeout_s {timeout_s!r}", retryable=False
            )
        self._requester = requester or _urllib_requester

    def add_note(self, note: Note) -> Receipt:
        data = json.dumps(note_payload(note), ensure_ascii=False).encode("utf-8")
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        request_headers.update(self.headers)
        try:
            res = self._requester(
                "POST", self.url, request_headers, data, self.timeout_s
            )
        except TransportError as exc:
            raise SinkError(
                f"webhook sink: {exc.message}", retryable=exc.retryable
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise SinkError(
                f"webhook sink: request timed out after {self.timeout_s:g}s",
                retryable=True,
            ) from exc
        except OSError as exc:
            raise SinkError(
                f"webhook sink: network error: {exc.strerror or exc}",
                retryable=True,
            ) from exc

        status = res.status
        if 200 <= status < 300:
            return Receipt(id=note.id, url=self.url)
        retryable = status in (408, 429) or status >= 500
        log.warning(
            "webhook sink HTTP %d (%s)",
            status,
            "retryable" if retryable else "non-retryable",
        )
        raise SinkError(f"webhook sink: HTTP {status}", retryable=retryable)
