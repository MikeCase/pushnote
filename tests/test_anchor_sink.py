import json
import urllib.parse
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from pushnote import paths
from pushnote.config import Config
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import AnchorSink, SinkError, available_sinks, create_sink
from pushnote.sinks.anchor import (
    HttpResult,
    TransportError,
    append_bullet_to_delta,
    default_token_file,
    delta_text,
    parse_delta,
)

BASE = "http://anchor.test:3240"
TOKEN = "dummy-token-not-real"


def day_id(day: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pushnote:daily:{day}"))


class FakeAnchor:
    """In-memory stand-in for the Anchor REST API (no network)."""

    def __init__(self, token: str = TOKEN):
        self.token = token
        self.tags: dict[str, dict] = {}
        self.notes: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict | None, dict]] = []
        self.override = None
        self.patch_hook = None
        self.tag_conflict_once = False

    # -- helpers -------------------------------------------------------

    def _note_view(self, note: dict) -> dict:
        return {
            "id": note["id"],
            "title": note["title"],
            "content": note["content"],
            "version": note["version"],
            "tagIds": list(note.get("tagIds", [])),
            "state": note.get("state", "active"),
            "isPinned": False,
            "isArchived": False,
            "permission": note.get("permission", "owner"),
            "createdAt": "2026-12-22T00:00:00.000Z",
            "updatedAt": "2026-12-22T00:00:00.000Z",
        }

    def add_tag(self, tag_id: str, name: str) -> None:
        self.tags[tag_id] = {
            "id": tag_id,
            "name": name,
            "color": None,
            "isDeleted": False,
            "version": 1,
        }

    def add_note(
        self,
        note_id: str,
        title: str,
        content: str = "",
        *,
        tag_ids: list[str] | None = None,
        version: int = 1,
        state: str = "active",
    ) -> dict:
        self.notes[note_id] = {
            "id": note_id,
            "title": title,
            "content": content,
            "version": version,
            "tagIds": list(tag_ids or []),
            "state": state,
            "permission": "owner",
        }
        return self.notes[note_id]

    def _json(self, status: int, payload) -> HttpResult:
        return HttpResult(status, json.dumps(payload, ensure_ascii=False))

    # -- requester -----------------------------------------------------

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        data: bytes | None,
        timeout: float,
    ) -> HttpResult:
        parts = urllib.parse.urlsplit(url)
        path = parts.path
        query = urllib.parse.parse_qs(parts.query)
        body = json.loads(data.decode("utf-8")) if data else None
        self.calls.append((method, path, body, dict(headers)))

        if self.override is not None:
            res = self.override(method, path, query, body)
            if res is not None:
                return res

        if headers.get("Authorization") != f"Bearer {self.token}":
            return self._json(401, {"message": "Invalid authentication token"})

        if path == "/api/tags" and method == "GET":
            tags = [t for t in self.tags.values() if not t.get("isDeleted")]
            return self._json(200, tags)

        if path == "/api/tags" and method == "POST":
            name = (body or {}).get("name", "")
            for tag in self.tags.values():
                if tag["name"] == name and not tag.get("isDeleted"):
                    if self.tag_conflict_once:
                        self.tag_conflict_once = False
                        return self._json(
                            409, {"message": "A tag with this name already exists"}
                        )
                    return self._json(
                        409, {"message": "A tag with this name already exists"}
                    )
            if self.tag_conflict_once:
                # Simulate a concurrent creator winning the race.
                self.tag_conflict_once = False
                tag_id = str(uuid.uuid4())
                self.add_tag(tag_id, name)
                return self._json(
                    409, {"message": "A tag with this name already exists"}
                )
            tag_id = str(uuid.uuid4())
            self.add_tag(tag_id, name)
            return self._json(201, self.tags[tag_id])

        if path.startswith("/api/tags/") and method == "DELETE":
            tag_id = path.rsplit("/", 1)[1]
            tag = self.tags.get(tag_id)
            if tag is None or tag.get("isDeleted"):
                return self._json(404, {"message": "Tag not found"})
            tag["isDeleted"] = True
            return self._json(200, tag)

        if path == "/api/notes" and method == "GET":
            search = (query.get("search") or [""])[0].lower()
            items = []
            for note in self.notes.values():
                if note.get("state") != "active":
                    continue
                if (
                    search
                    and search not in note["title"].lower()
                    and search not in (note.get("content") or "").lower()
                ):
                    continue
                items.append(self._note_view(note))
            return self._json(200, items)

        if path == "/api/notes" and method == "POST":
            assert isinstance(body, dict)
            note_id = body.get("id") or str(uuid.uuid4())
            existing = self.notes.get(note_id)
            if existing is not None:
                if existing.get("state") == "deleted":
                    return self._json(404, {"message": "Note not found"})
                return self._json(201, self._note_view(existing))
            tag_ids = [
                tid
                for tid in body.get("tagIds", [])
                if tid in self.tags and not self.tags[tid].get("isDeleted")
            ]
            note = self.add_note(
                note_id,
                body["title"],
                body.get("content", ""),
                tag_ids=tag_ids,
            )
            return self._json(201, self._note_view(note))

        if path.startswith("/api/notes/"):
            rest = path[len("/api/notes/") :]
            if rest.endswith("/permanent") and method == "DELETE":
                note_id = rest[: -len("/permanent")]
                note = self.notes.get(note_id)
                if note is None:
                    return self._json(404, {"message": "Note not found"})
                note["state"] = "deleted"
                note["version"] += 1
                return self._json(200, self._note_view(note))
            note_id = rest
            note = self.notes.get(note_id)
            if note is None or note.get("state") == "deleted":
                return self._json(404, {"message": "Note not found"})
            if method == "GET":
                return self._json(200, self._note_view(note))
            if method == "PATCH":
                assert isinstance(body, dict)
                if self.patch_hook is not None:
                    self.patch_hook(self, note, body)
                base = body.get("baseVersion")
                if base is not None and base != note["version"]:
                    return self._json(
                        409,
                        {
                            "message": "Note was changed by someone else",
                            "serverNote": self._note_view(note),
                        },
                    )
                if "content" in body:
                    note["content"] = body["content"]
                if "title" in body:
                    note["title"] = body["title"]
                if "tagIds" in body:
                    note["tagIds"] = list(body["tagIds"])
                note["version"] += 1
                return self._json(200, self._note_view(note))
            if method == "DELETE":
                note["state"] = "trashed"
                note["version"] += 1
                return self._json(200, self._note_view(note))

        return self._json(404, {"message": "Not found"})


def make_sink(tmp_path, fake, **overrides) -> AnchorSink:
    token_file = tmp_path / "anchor.token"
    if not token_file.exists():
        token_file.write_text(TOKEN, encoding="utf-8")
    cfg = {
        "base_url": BASE,
        "token_file": str(token_file),
        "tag": "voice",
        "timeout_s": 5,
    }
    cfg.update(overrides)
    return AnchorSink(cfg, requester=fake)


def make_note(
    text: str = "hello world",
    day: int = 22,
    minute: int = 32,
    note_id: str | None = "n-1",
    context: Context | None = None,
) -> Note:
    return Note(
        id=note_id or f"id-{day}-{minute}",
        created_at=datetime(2026, 12, day, 14, minute),
        text=text,
        context=context
        if context is not None
        else Context(repo="pushnote", app="Code"),
    )


# ---------------------------------------------------------------------------
# create / append / tags
# ---------------------------------------------------------------------------


def test_creates_daily_note_with_tag_and_appends_bullet(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake)
    note = make_note()
    receipt = sink.add_note(note)

    expected_id = day_id("2026-12-22")
    assert receipt.id == expected_id
    assert receipt.url == f"{BASE}/notes/{expected_id}"

    assert len(fake.tags) == 1
    tag = next(iter(fake.tags.values()))
    assert tag["name"] == "voice"
    assert len(fake.notes) == 1
    stored = fake.notes[expected_id]
    assert stored["title"] == "Voice notes — 2026-12-22"
    assert stored["tagIds"] == [tag["id"]]
    text = delta_text(parse_delta(stored["content"]))
    assert text == (
        "- 14:32 — hello world\n  `pushnote` · repo `pushnote` · app `Code`\n"
    )

    paths = [(m, p) for m, p, _, _ in fake.calls]
    assert paths == [
        ("GET", "/api/tags"),
        ("POST", "/api/tags"),
        ("GET", "/api/notes"),
        ("POST", "/api/notes"),
        ("GET", f"/api/notes/{expected_id}"),
        ("PATCH", f"/api/notes/{expected_id}"),
    ]
    patch_body = fake.calls[-1][2]
    assert set(patch_body) == {"content", "baseVersion"}
    assert patch_body["baseVersion"] == 1
    # Authorization header is the bearer token (not logged anywhere).
    assert fake.calls[0][3]["Authorization"] == f"Bearer {TOKEN}"
    # create included tagIds and a deterministic UUID
    create_body = fake.calls[3][2]
    assert create_body["id"] == expected_id
    assert create_body["tagIds"] == [tag["id"]]


def test_second_note_same_day_appends_without_recreating(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake)
    sink.add_note(make_note("first", minute=32))
    sink.add_note(make_note("second", minute=40, note_id="n-2"))

    assert len(fake.notes) == 1
    assert len(fake.tags) == 1
    stored = fake.notes[day_id("2026-12-22")]
    text = delta_text(parse_delta(stored["content"]))
    assert text == (
        "- 14:32 — first\n"
        "  `pushnote` · repo `pushnote` · app `Code`\n"
        "\n"
        "- 14:40 — second\n"
        "  `pushnote` · repo `pushnote` · app `Code`\n"
    )
    assert stored["version"] == 3
    posts = [c for c in fake.calls if c[0] == "POST" and c[1] == "/api/notes"]
    assert len(posts) == 1  # second note found the existing note via search
    tag_posts = [c for c in fake.calls if c[0] == "POST" and c[1] == "/api/tags"]
    assert len(tag_posts) == 1
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert [p[2]["baseVersion"] for p in patches] == [1, 2]
    assert all(set(p[2]) == {"content", "baseVersion"} for p in patches)


def test_reuses_existing_tag(tmp_path):
    fake = FakeAnchor()
    fake.add_tag("tag-voice", "voice")
    sink = make_sink(tmp_path, fake)
    sink.add_note(make_note())

    assert [c for c in fake.calls if c[0] == "POST" and c[1] == "/api/tags"] == []
    stored = fake.notes[day_id("2026-12-22")]
    assert stored["tagIds"] == ["tag-voice"]


def test_empty_tag_config_skips_tags(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake, tag="")
    sink.add_note(make_note())
    assert [c for c in fake.calls if c[1] == "/api/tags"] == []
    stored = fake.notes[day_id("2026-12-22")]
    assert stored["tagIds"] == []


def test_existing_note_keeps_its_tags_on_content_update(tmp_path):
    fake = FakeAnchor()
    fake.add_tag("tag-voice", "voice")
    fake.add_tag("tag-a", "alpha")
    fake.add_tag("tag-b", "beta")
    note_id = day_id("2026-12-22")
    fake.add_note(
        note_id,
        "Voice notes — 2026-12-22",
        json.dumps({"ops": [{"insert": "existing line\n"}]}),
        tag_ids=["tag-a", "tag-b"],
        version=7,
    )
    sink = make_sink(tmp_path, fake)
    sink.add_note(make_note())

    stored = fake.notes[note_id]
    assert stored["tagIds"] == ["tag-a", "tag-b"]
    assert stored["title"] == "Voice notes — 2026-12-22"
    assert stored["version"] == 8
    text = delta_text(parse_delta(stored["content"]))
    assert text.startswith("existing line\n\n- 14:32 — hello world\n")
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert len(patches) == 1
    assert set(patches[0][2]) == {"content", "baseVersion"}
    assert patches[0][2]["baseVersion"] == 7
    assert [c for c in fake.calls if c[0] == "POST"] == []


def test_different_days_create_separate_notes(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake)
    r22 = sink.add_note(make_note("day 22", day=22))
    r23 = sink.add_note(make_note("day 23", day=23, note_id="n-23"))

    assert r22.id == day_id("2026-12-22")
    assert r23.id == day_id("2026-12-23")
    assert set(fake.notes) == {r22.id, r23.id}
    assert fake.notes[r22.id]["title"] == "Voice notes — 2026-12-22"
    assert fake.notes[r23.id]["title"] == "Voice notes — 2026-12-23"
    assert len([c for c in fake.calls if c[0] == "POST" and c[1] == "/api/notes"]) == 2
    assert len([c for c in fake.calls if c[0] == "POST" and c[1] == "/api/tags"]) == 1


def test_multiline_text_and_unicode_in_delta(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake)
    note = make_note(
        'line one with "quotes" & <tag>\nline two — café',
        context=Context(repo="acme/service", branch="fix/backoff"),
    )
    sink.add_note(note)
    stored = fake.notes[day_id("2026-12-22")]
    # Content is a JSON string whose plain text preserves the lines.
    parsed = json.loads(stored["content"])
    assert isinstance(parsed["ops"], list)
    text = delta_text(parsed["ops"])
    assert (
        '- 14:32 — line one with "quotes" & <tag>\n'
        "  line two — café\n"
        "  `pushnote` · repo `acme/service` · branch `fix/backoff`\n"
    ) == text


def test_repeated_note_is_not_duplicated(tmp_path):
    fake = FakeAnchor()
    sink = make_sink(tmp_path, fake)
    note = make_note("once", note_id="same")
    r1 = sink.add_note(note)
    r2 = sink.add_note(note)
    assert r1 == r2
    stored = fake.notes[day_id("2026-12-22")]
    text = delta_text(parse_delta(stored["content"]))
    assert text.count("- 14:32 — once") == 1
    assert len([c for c in fake.calls if c[0] == "PATCH"]) == 1


# ---------------------------------------------------------------------------
# conflict handling
# ---------------------------------------------------------------------------


def test_conflict_reloads_and_merges_other_edit(tmp_path):
    fake = FakeAnchor()
    note_id = day_id("2026-12-22")
    fake.add_note(
        note_id,
        "Voice notes — 2026-12-22",
        json.dumps({"ops": [{"insert": "\n"}]}),
        version=3,
    )
    state = {"fired": False}

    def hook(fake_self, note, body):
        if not state["fired"]:
            state["fired"] = True
            # Another writer saved an edit after our GET.
            ops = parse_delta(note["content"])
            ops.append({"insert": "- 14:31 — other writer\n"})
            note["content"] = json.dumps({"ops": ops})
            note["version"] += 1

    fake.patch_hook = hook
    sink = make_sink(tmp_path, fake)
    receipt = sink.add_note(make_note("mine", minute=32))

    assert receipt.id == note_id
    stored = fake.notes[note_id]
    text = delta_text(parse_delta(stored["content"]))
    assert "- 14:31 — other writer" in text
    assert "- 14:32 — mine" in text
    assert text.index("other writer") < text.index("mine")
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert [p[2]["baseVersion"] for p in patches] == [3, 4]
    assert stored["version"] == 5
    gets = [c for c in fake.calls if c[0] == "GET" and c[1] == f"/api/notes/{note_id}"]
    assert len(gets) == 2


def test_conflict_when_bullet_already_saved_does_not_duplicate(tmp_path):
    fake = FakeAnchor()
    note_id = day_id("2026-12-22")
    fake.add_note(
        note_id,
        "Voice notes — 2026-12-22",
        json.dumps({"ops": [{"insert": "\n"}]}),
        version=1,
    )

    def hook(fake_self, note, body):
        # Simulate another writer saving the exact same content first.
        note["content"] = body["content"]
        note["version"] += 1

    fake.patch_hook = hook
    sink = make_sink(tmp_path, fake)
    receipt = sink.add_note(make_note("mine"))

    assert receipt.id == note_id
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert len(patches) == 1  # 409 then retry saw the bullet already present
    gets = [c for c in fake.calls if c[0] == "GET" and c[1] == f"/api/notes/{note_id}"]
    assert len(gets) == 2
    text = delta_text(parse_delta(fake.notes[note_id]["content"]))
    assert text.count("- 14:32 — mine") == 1


def test_persistent_conflict_raises_retryable(tmp_path):
    fake = FakeAnchor()
    note_id = day_id("2026-12-22")
    fake.add_note(
        note_id,
        "Voice notes — 2026-12-22",
        json.dumps({"ops": [{"insert": "\n"}]}),
        version=1,
    )

    def hook(fake_self, note, body):
        note["version"] += 1
        note["content"] = json.dumps({"ops": [{"insert": f"edit {note['version']}\n"}]})

    fake.patch_hook = hook
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "kept changing" in excinfo.value.message
    assert len([c for c in fake.calls if c[0] == "PATCH"]) == 3


# ---------------------------------------------------------------------------
# auth / error classification / token handling
# ---------------------------------------------------------------------------


def test_401_fails_fast_after_single_request(tmp_path):
    fake = FakeAnchor()
    fake.override = lambda m, p, q, b: HttpResult(
        401, '{"message":"Invalid authentication token"}'
    )
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert excinfo.value.message == "Anchor: token rejected"
    assert len(fake.calls) == 1
    assert TOKEN not in excinfo.value.message


@pytest.mark.parametrize("status", [400, 403, 404, 422])
def test_other_4xx_are_non_retryable(tmp_path, status):
    fake = FakeAnchor()
    fake.override = lambda m, p, q, b: HttpResult(
        status, json.dumps({"message": "nope"})
    )
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert f"HTTP {status}" in excinfo.value.message
    assert len(fake.calls) == 1


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_5xx_and_rate_limit_are_retryable(tmp_path, status):
    fake = FakeAnchor()
    fake.override = lambda m, p, q, b: HttpResult(
        status, json.dumps({"message": "busy"})
    )
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert f"HTTP {status}" in excinfo.value.message
    assert len(fake.calls) == 1


def test_transport_error_is_retryable(tmp_path):
    fake = FakeAnchor()

    def override(m, p, q, b):
        raise TransportError("network error: connection refused", retryable=True)

    fake.override = override
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "network error" in excinfo.value.message


def test_tag_created_concurrently_409_then_reused(tmp_path):
    fake = FakeAnchor()
    fake.tag_conflict_once = True
    sink = make_sink(tmp_path, fake)
    sink.add_note(make_note())
    assert len(fake.tags) == 1
    tag_id = next(iter(fake.tags))
    assert fake.notes[day_id("2026-12-22")]["tagIds"] == [tag_id]


def test_missing_token_file_fails_lazily_without_requests(tmp_path):
    fake = FakeAnchor()
    missing = tmp_path / "nope.token"
    sink = AnchorSink(
        {"base_url": BASE, "token_file": str(missing), "tag": "voice"},
        requester=fake,
    )
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "token file not found" in excinfo.value.message
    assert str(missing) in excinfo.value.message
    assert fake.calls == []


def test_empty_token_file_fails_lazily(tmp_path):
    fake = FakeAnchor()
    token_file = tmp_path / "empty.token"
    token_file.write_text("  \n", encoding="utf-8")
    sink = make_sink(tmp_path, fake, token_file=str(token_file))
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "token file is empty" in excinfo.value.message
    assert fake.calls == []


def test_env_token_overrides_token_file(tmp_path, monkeypatch):
    fake = FakeAnchor(token="env-token-value")
    monkeypatch.setenv("ANCHOR_API_TOKEN", "env-token-value")
    sink = AnchorSink(
        {"base_url": BASE, "token_file": str(tmp_path / "missing.token"), "tag": ""},
        requester=fake,
    )
    sink.add_note(make_note())
    assert fake.calls[0][3]["Authorization"] == "Bearer env-token-value"
    assert "env-token-value" not in json.dumps(
        [c[2] for c in fake.calls if c[2] is not None]
    )


def test_invalid_delta_is_non_retryable(tmp_path):
    fake = FakeAnchor()
    note_id = day_id("2026-12-22")
    fake.add_note(note_id, "Voice notes — 2026-12-22", "not a delta", version=1)
    sink = make_sink(tmp_path, fake)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert len([c for c in fake.calls if c[0] == "PATCH"]) == 0


def test_invalid_timeout_config():
    with pytest.raises(SinkError) as excinfo:
        AnchorSink({"timeout_s": "soon"})
    assert excinfo.value.retryable is False
    with pytest.raises(SinkError) as excinfo2:
        AnchorSink({"timeout_s": 0})
    assert excinfo2.value.retryable is False


# ---------------------------------------------------------------------------
# delta helper unit tests / registry
# ---------------------------------------------------------------------------


def test_delta_append_helpers():
    ops = parse_delta(
        '{"ops":[{"insert":"Hello"},{"insert":"\\n","attributes":{"header":1}},{"insert":"body\\n"}]}'
    )
    assert delta_text(ops) == "Hello\nbody\n"
    new_ops = append_bullet_to_delta(ops, "- 14:32 — x\n  meta")
    assert new_ops[:3] == ops  # existing ops untouched
    assert new_ops[-1] == {"insert": "\n- 14:32 — x\n  meta\n"}
    assert append_bullet_to_delta([], "b") == [{"insert": "b\n"}]
    assert append_bullet_to_delta(parse_delta('{"ops":[]}'), "b") == [{"insert": "b\n"}]
    assert append_bullet_to_delta(
        parse_delta('{"ops":[{"insert":"no newline"}]}'), "b"
    )[-1] == {"insert": "\n\nb\n"}
    assert parse_delta(None) == []
    assert parse_delta("") == []
    from pushnote.sinks.anchor import dump_delta

    assert parse_delta(dump_delta(ops)) == ops


def test_registry_and_factory(tmp_path):
    names = available_sinks()
    assert {"anchor", "markdown", "notecraft"} <= set(names)
    cfg = Config(
        sink="anchor",
        sinks={
            "anchor": {
                "type": "anchor",
                "label": "Anchor",
                "enabled": True,
                "base_url": BASE,
                "token_file": str(tmp_path / "missing.token"),
                "tag": "voice",
                "timeout_s": 3,
            }
        },
    )
    sink = create_sink(cfg)
    assert isinstance(sink, AnchorSink)
    assert sink.base_url == BASE
    assert sink.token_file == tmp_path / "missing.token"
    assert sink.tag == "voice"
    assert sink.timeout_s == 3


def test_constructor_defaults():
    sink = AnchorSink({})
    assert sink.base_url == "http://localhost:3240"
    assert sink.token_file == paths.expand_path(default_token_file())
    assert sink.tag == "voice"
    assert sink.timeout_s == 10.0
