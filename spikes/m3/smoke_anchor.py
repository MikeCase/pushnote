#!/usr/bin/env python3
"""Live smoke test for the Anchor sink (manual; not collected by pytest).

Runs against the real Anchor instance using the token file:

1. One authenticated preflight request (GET /api/tags); a 401 stops at once.
2. Adds a throwaway note (1999-01-01) twice through AnchorSink and verifies the
   note exists, carries the ``voice`` tag, and contains the bullet exactly once.
3. Prints the receipt id and web URL.
4. Cleans up: trashes and permanently deletes the note, verifies GET is 404 and
   the note is absent from the list, and removes the ``voice`` tag if this run
   created it.

The token is never printed.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from pushnote.context import Context  # noqa: E402
from pushnote.note import Note  # noqa: E402
from pushnote.sinks.anchor import (  # noqa: E402
    DEFAULT_BASE_URL,
    DEFAULT_TOKEN_FILE,
    AnchorSink,
    delta_text,
    parse_delta,
)

BASE = DEFAULT_BASE_URL
TOKEN_PATH = Path(DEFAULT_TOKEN_FILE).expanduser()
TAG = "voice"
DAY = "1999-01-01"
TITLE = f"Voice notes — {DAY}"


def _read_token() -> str:
    return TOKEN_PATH.read_text(encoding="utf-8").strip()


TOKEN = ""


def _redact(text: str) -> str:
    return text.replace(TOKEN, "<redacted>") if TOKEN else text


def _api(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", "Authorization": f"Bearer {TOKEN}"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SystemExit(f"transport error: {_redact(str(exc))}") from exc


def main() -> int:
    global TOKEN
    if not TOKEN_PATH.is_file():
        print(f"FAIL: token file missing: {TOKEN_PATH}", file=sys.stderr)
        return 1
    TOKEN = _read_token()
    if not TOKEN:
        print(f"FAIL: token file empty: {TOKEN_PATH}", file=sys.stderr)
        return 1

    # --- preflight: exactly one authenticated request, fail fast on 401 ----
    status, body = _api("GET", "/api/tags")
    if status == 401:
        print("FAIL: Anchor rejected the token (401); stopping.", file=sys.stderr)
        return 1
    if status != 200:
        print(
            f"FAIL: preflight GET /api/tags -> {status}: {_redact(body)[:200]}",
            file=sys.stderr,
        )
        return 1
    tags_before = json.loads(body)
    tag_existed_before = any(
        isinstance(t, dict) and t.get("name") == TAG for t in tags_before
    )
    print(
        f"preflight ok: {len(tags_before)} tag(s); {TAG!r} existed before: {tag_existed_before}"
    )

    # --- sink flow --------------------------------------------------------
    sink = AnchorSink(
        {"base_url": BASE, "token_file": str(TOKEN_PATH), "tag": TAG, "timeout_s": 10}
    )
    note = Note(
        id=f"smoke-{uuid.uuid4().hex}",
        created_at=datetime(1999, 1, 1, 14, 32),
        text="pushnote anchor smoke — safe to delete",
        context=Context(repo="pushnote-smoke", app="smoke"),
    )
    r1 = sink.add_note(note)
    r2 = sink.add_note(note)
    assert r1 == r2, (r1, r2)
    assert r1.url == f"{BASE}/notes/{r1.id}", r1
    print(f"receipt: id={r1.id} url={r1.url}")

    # --- verify server state ---------------------------------------------
    st, body = _api("GET", f"/api/notes/{r1.id}")
    assert st == 200, (st, _redact(body)[:200])
    data = json.loads(body)
    assert data["title"] == TITLE, data.get("title")
    assert isinstance(data.get("version"), int)
    content = data.get("content") or ""
    text = delta_text(parse_delta(content))
    bullet = "- 14:32 — pushnote anchor smoke — safe to delete"
    count = text.count(bullet)
    assert count == 1, f"expected bullet once, found {count}: {text!r}"
    assert data.get("tagIds"), "daily note was created without the voice tag"
    tag_ids = data["tagIds"]
    print(
        f"note ok: title={data['title']!r} version={data['version']} "
        f"tags={len(tag_ids)} bullet_count={count}"
    )

    # --- cleanup: trash, then permanent delete ---------------------------
    st, body = _api("DELETE", f"/api/notes/{r1.id}")
    print(f"DELETE /api/notes/{r1.id} -> {st}")
    assert st == 200, _redact(body)[:200]
    st, body = _api("DELETE", f"/api/notes/{r1.id}/permanent")
    print(f"DELETE /api/notes/{r1.id}/permanent -> {st}")
    assert st == 200, _redact(body)[:200]

    st, body = _api("GET", f"/api/notes/{r1.id}")
    print(f"GET deleted note -> {st} (want 404)")
    assert st == 404, (st, _redact(body)[:200])

    query = urllib.parse.quote(TITLE, safe="")
    st, body = _api("GET", f"/api/notes?search={query}&limit=50")
    assert st == 200, _redact(body)[:200]
    hits = json.loads(body)
    assert all(n.get("id") != r1.id for n in hits), "deleted note still listed"
    print(f"list search after delete -> {len(hits)} hit(s), throwaway absent")

    # --- remove the tag only if this run created it ----------------------
    if not tag_existed_before:
        st, body = _api("GET", "/api/tags")
        assert st == 200
        tag_obj = next(
            (
                t
                for t in json.loads(body)
                if isinstance(t, dict) and t.get("name") == TAG
            ),
            None,
        )
        assert tag_obj is not None, "created voice tag not found before cleanup"
        st, body = _api("DELETE", f"/api/tags/{tag_obj['id']}")
        assert st == 200, _redact(body)[:200]
        st, body = _api("GET", "/api/tags")
        assert st == 200
        assert all(
            not (isinstance(t, dict) and t.get("name") == TAG) for t in json.loads(body)
        ), "deleted tag still listed"
        print(f"tag cleanup ok: deleted created {TAG!r} tag")
    else:
        print(f"tag cleanup skipped: {TAG!r} existed before this smoke")

    print("ANCHOR SMOKE OK — cleaned up")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
