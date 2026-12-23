import json
import sys
import threading
import time
from pathlib import Path

import pytest

from pushnote import notifier as notifier_mod
from pushnote.config import PreviewConfig
from pushnote.notifier import (
    Notifier,
    PreviewResult,
    destination_label,
    parse_overlay_output,
    resolve_overlay_bin,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("PUSHNOTE_OVERLAY_BIN", raising=False)
    # Never touch the real X11 display in tests.
    monkeypatch.setattr(
        notifier_mod.focus, "capture_active_window", lambda *a, **k: None
    )
    monkeypatch.setattr(notifier_mod.focus, "restore_focus", lambda *a, **k: True)


def write_py_script(path: Path, body: str) -> Path:
    if sys.platform == "win32":
        body_path = path.with_name(path.name + ".py")
        body_path.write_text(
            "import os, sys\n"
            "sys.argv[0] = os.environ.get('PUSHNOTE_SCRIPT_ARGV0', sys.argv[0])\n"
            + body
            + "\n",
            encoding="utf-8",
        )
        launcher = path.with_name(path.name + ".cmd")
        launcher.write_text(
            "@echo off\r\n"
            'set "PUSHNOTE_SCRIPT_ARGV0=%~f0"\r\n'
            f'"{sys.executable}" "%~dp0{body_path.name}" %*\r\n',
            encoding="utf-8",
        )
        return launcher
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def make_overlay(
    tmp_path: Path,
    stdout_line: str,
    *,
    stderr: str = "",
    exit_code: int = 0,
    sleep_s: float = 0.0,
) -> tuple[Path, Path]:
    side = tmp_path / "overlay_stdin.json"
    body = f"""
import sys, time
raw = sys.stdin.read()
open({str(side)!r}, "w", encoding="utf-8").write(raw)
if {sleep_s!r}:
    time.sleep({sleep_s!r})
if {stderr!r}:
    sys.stderr.write({stderr!r})
sys.stdout.write({stdout_line!r})
sys.exit({exit_code})
"""
    return write_py_script(tmp_path / "fake-overlay", body), side


def make_kdialog(tmp_path: Path, edited: str = "kdialog text") -> tuple[Path, Path]:
    side = tmp_path / "kdialog_argv.json"
    body = f"""
import json, sys
open({str(side)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv))
sys.stdout.write({edited!r} + "\\n")
"""
    return write_py_script(tmp_path / "fake-kdialog", body), side


def make_notifier(
    *,
    mode: str = "overlay",
    overlay_bin: str = "",
    timeout_s: float = 5.0,
    kdialog: str | None = None,
) -> Notifier:
    n = Notifier(PreviewConfig(mode=mode, timeout_s=timeout_s, overlay_bin=overlay_bin))
    n.kdialog = kdialog
    n.notify_send = None
    n.gdbus = None
    n.popups = []
    n.popup = lambda message, seconds=5, title="pushnote": n.popups.append(message)
    return n


# ---------------------------------------------------------------------------
# destination label / output parsing
# ---------------------------------------------------------------------------


def test_destination_labels():
    assert destination_label("markdown") == "Markdown"
    assert destination_label("notecraft") == "Notecraft"
    assert destination_label("anchor") == "Anchor"
    assert destination_label("my_sink") == "My Sink"
    assert destination_label("fake") == "Fake"
    assert destination_label("") == ""


def test_parse_overlay_output_actions():
    assert parse_overlay_output('{"action":"save","text":"hi"}\n') == PreviewResult(
        "save", "hi"
    )
    assert parse_overlay_output('{"action":"discard"}') == PreviewResult("discard", "")
    assert parse_overlay_output('{"action":"rerecord"}') == PreviewResult(
        "rerecord", ""
    )
    # blank save becomes discard
    assert parse_overlay_output('{"action":"save","text":"   "}') == PreviewResult(
        "discard", ""
    )


def test_parse_overlay_output_destination():
    assert parse_overlay_output(
        '{"action":"save","text":"hi","destination":"anchor"}'
    ) == PreviewResult("save", "hi", "anchor")
    assert parse_overlay_output(
        '{"action":"discard","destination":"markdown"}'
    ) == PreviewResult("discard", "", "markdown")
    assert parse_overlay_output(
        '{"action":"rerecord","destination":"notecraft"}'
    ) == PreviewResult("rerecord", "", "notecraft")
    assert parse_overlay_output(
        '{"action":"save","text":"   ","destination":"anchor"}'
    ) == PreviewResult("discard", "", "anchor")
    # Missing / non-string / blank destination is tolerated as None.
    assert parse_overlay_output('{"action":"save","text":"hi"}') == PreviewResult(
        "save", "hi", None
    )
    assert parse_overlay_output(
        '{"action":"save","text":"hi","destination":null}'
    ) == PreviewResult("save", "hi", None)
    assert parse_overlay_output(
        '{"action":"save","text":"hi","destination":5}'
    ) == PreviewResult("save", "hi", None)
    assert parse_overlay_output(
        '{"action":"discard","destination":""}'
    ) == PreviewResult("discard", "", None)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        '{"action":"bogus"}',
        '{"action":"save","text":5}',
        '{"action":"save","text":"a"}\n{"action":"save","text":"b"}\n',
        "[]",
    ],
)
def test_parse_overlay_output_malformed(raw):
    assert parse_overlay_output(raw) is None


# ---------------------------------------------------------------------------
# overlay invocation
# ---------------------------------------------------------------------------


def test_overlay_save_payload_and_result(tmp_path):
    overlay, side = make_overlay(tmp_path, '{"action":"save","text":"edited text"}\n')
    n = make_notifier(overlay_bin=str(overlay))
    res = n.edit(
        "pushnote — repo pushnote",
        "raw transcript",
        chips=["repo pushnote", "app Code"],
        destination="Markdown",
    )
    assert res == PreviewResult("save", "edited text")
    payload = json.loads(side.read_text(encoding="utf-8"))
    assert payload == {
        "text": "raw transcript",
        "chips": ["repo pushnote", "app Code"],
        "destination": "Markdown",
        "timeout_s": 5,
    }


def test_overlay_payload_with_destinations_and_default(tmp_path):
    overlay, side = make_overlay(
        tmp_path, '{"action":"save","destination":"anchor","text":"ok"}\n'
    )
    n = make_notifier(overlay_bin=str(overlay))
    options = [
        ("markdown", "Markdown"),
        ("notecraft", "Notecraft"),
        ("anchor", "Anchor"),
    ]
    res = n.edit(
        "pushnote — repo pushnote",
        "raw transcript",
        chips=["repo pushnote"],
        destination="Markdown",
        destinations=options,
        default_destination="notecraft",
    )
    assert res == PreviewResult("save", "ok", "anchor")
    payload = json.loads(side.read_text(encoding="utf-8"))
    assert payload == {
        "text": "raw transcript",
        "chips": ["repo pushnote"],
        "destinations": [
            {"id": "markdown", "label": "Markdown"},
            {"id": "notecraft", "label": "Notecraft"},
            {"id": "anchor", "label": "Anchor"},
        ],
        "destination": "notecraft",
        "timeout_s": 5,
    }


def test_overlay_unknown_default_destination_uses_first_option(tmp_path):
    overlay, side = make_overlay(tmp_path, '{"action":"discard","destination":"b"}\n')
    n = make_notifier(overlay_bin=str(overlay))
    res = n.edit(
        "t",
        "raw",
        destinations=[("a", "A"), ("b", "B")],
        default_destination="nope",
    )
    assert res == PreviewResult("discard", "", "b")
    payload = json.loads(side.read_text(encoding="utf-8"))
    assert payload["destination"] == "a"


def test_kdialog_ignores_destination_picker(tmp_path):
    kdialog, _ = make_kdialog(tmp_path, "from kdialog")
    n = make_notifier(mode="kdialog", kdialog=str(kdialog))
    res = n.edit(
        "t",
        "raw",
        destinations=[("markdown", "Markdown"), ("anchor", "Anchor")],
        default_destination="anchor",
    )
    assert res == PreviewResult("save", "from kdialog", None)


def test_stub_notifier_accepts_destinations_and_returns_default():
    from pushnote.stub import StubNotifier

    n = StubNotifier()
    res = n.edit(
        "t",
        "raw",
        destinations=[("a", "A"), ("b", "B")],
        default_destination="b",
    )
    assert res == PreviewResult("save", "raw", "b")
    assert n.edit("t", "raw") == PreviewResult("save", "raw", None)


def test_overlay_discard_and_rerecord(tmp_path):
    overlay, _ = make_overlay(tmp_path, '{"action":"discard"}\n')
    n = make_notifier(overlay_bin=str(overlay))
    assert n.edit("t", "raw") == PreviewResult("discard", "")

    overlay2, _ = make_overlay(tmp_path, '{"action":"rerecord"}\n')
    n2 = make_notifier(overlay_bin=str(overlay2))
    assert n2.edit("t", "raw") == PreviewResult("rerecord", "")


def test_overlay_ignores_harmless_stderr_on_success(tmp_path):
    overlay, _ = make_overlay(
        tmp_path,
        '{"action":"save","text":"ok"}\n',
        stderr="transparency unavailable ... drawing it opaque\n",
    )
    n = make_notifier(overlay_bin=str(overlay))
    assert n.edit("t", "raw") == PreviewResult("save", "ok")


def test_overlay_malformed_output_falls_back_to_save_as_is(tmp_path):
    overlay, _ = make_overlay(tmp_path, "garbage\n")
    n = make_notifier(overlay_bin=str(overlay), kdialog=None)
    assert n.edit("t", "original text") == PreviewResult("save", "original text")


def test_overlay_nonzero_exit_falls_back_to_kdialog(tmp_path):
    overlay, _ = make_overlay(tmp_path, '{"action":"save","text":"x"}\n', exit_code=2)
    kdialog, argv_side = make_kdialog(tmp_path, "from kdialog")
    n = make_notifier(overlay_bin=str(overlay), kdialog=str(kdialog))
    res = n.edit("title T", "orig", prompt="prompt P")
    assert res == PreviewResult("save", "from kdialog")
    argv = json.loads(argv_side.read_text(encoding="utf-8"))
    assert argv == [
        str(kdialog),
        "--title",
        "title T",
        "--inputbox",
        "prompt P",
        "orig",
    ]


def test_overlay_missing_binary_falls_back(tmp_path):
    missing = str(tmp_path / "no-such-overlay")
    # overlay mode, no kdialog -> save as-is, never loses the note
    n = make_notifier(mode="overlay", overlay_bin=missing, kdialog=None)
    assert n.overlay_bin is None
    assert n.edit("t", "keep me") == PreviewResult("save", "keep me")
    assert any("saved transcript as-is" in p for p in n.popups)

    # auto mode, kdialog available -> kdialog
    kdialog, _ = make_kdialog(tmp_path, "via kdialog")
    n2 = make_notifier(mode="auto", overlay_bin=missing, kdialog=str(kdialog))
    assert n2.edit("t", "orig") == PreviewResult("save", "via kdialog")


def test_overlay_cancel_event_discards(tmp_path):
    overlay, _ = make_overlay(tmp_path, '{"action":"save","text":"x"}\n', sleep_s=10.0)
    n = make_notifier(overlay_bin=str(overlay), timeout_s=30.0)
    cancel = threading.Event()
    timer = threading.Timer(0.15, cancel.set)
    timer.start()
    t0 = time.monotonic()
    try:
        res = n.edit("t", "orig", cancel_event=cancel)
    finally:
        timer.cancel()
    elapsed = time.monotonic() - t0
    assert res == PreviewResult("discard", "")
    assert elapsed < 3.0


def test_overlay_backstop_timeout_saves_as_is(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier_mod, "BACKSTOP_GRACE_S", 0.1)
    overlay, _ = make_overlay(tmp_path, '{"action":"save","text":"x"}\n', sleep_s=10.0)
    n = make_notifier(overlay_bin=str(overlay), timeout_s=0.1)
    t0 = time.monotonic()
    res = n.edit("t", "orig")
    assert res == PreviewResult("save", "orig")
    assert time.monotonic() - t0 < 3.0


def test_kdialog_mode_without_kdialog_saves_as_is():
    n = make_notifier(mode="kdialog", kdialog=None)
    assert n.edit("t", "raw") == PreviewResult("save", "raw")


def test_none_mode_saves_as_is(tmp_path):
    overlay, _ = make_overlay(tmp_path, '{"action":"discard"}\n')
    n = make_notifier(mode="none", overlay_bin=str(overlay))
    assert n.edit("t", "raw") == PreviewResult("save", "raw")


def test_focus_capture_and_restore_around_overlay(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notifier_mod.focus,
        "capture_active_window",
        lambda *a, **k: calls.append("capture") or "0x123",
    )
    monkeypatch.setattr(
        notifier_mod.focus, "restore_focus", lambda win: calls.append(("restore", win))
    )
    overlay, _ = make_overlay(tmp_path, '{"action":"save","text":"ok"}\n')
    n = make_notifier(overlay_bin=str(overlay))
    n.edit("t", "raw")
    assert calls == ["capture", ("restore", "0x123")]


# ---------------------------------------------------------------------------
# binary resolution
# ---------------------------------------------------------------------------


def test_resolve_overlay_bin_env_override(tmp_path, monkeypatch):
    script = write_py_script(tmp_path / "ov", "print('x')")
    monkeypatch.setenv("PUSHNOTE_OVERLAY_BIN", str(script))
    assert resolve_overlay_bin("") == str(script)
    # explicit arg wins over env
    other = write_py_script(tmp_path / "ov2", "print('y')")
    assert resolve_overlay_bin(str(other)) == str(other)
    # missing explicit/env path does NOT fall through
    monkeypatch.setenv("PUSHNOTE_OVERLAY_BIN", str(tmp_path / "missing"))
    assert resolve_overlay_bin("") is None
    assert resolve_overlay_bin(str(tmp_path / "missing2")) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX overlay search paths")
def test_resolve_overlay_bin_search_order(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(notifier_mod, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(notifier_mod.shutil, "which", lambda name: None)

    local = tmp_path / ".local" / "bin" / "pushnote-overlay"
    local.parent.mkdir(parents=True)
    write_py_script(local, "print('local')")
    assert resolve_overlay_bin("") == str(local)

    # ~/.local/bin missing -> repo release build
    local.unlink()
    rel = tmp_path / "overlay" / "target" / "release" / "pushnote-overlay"
    rel.parent.mkdir(parents=True)
    write_py_script(rel, "print('rel')")
    assert resolve_overlay_bin("") == str(rel)

    # none on disk -> shutil.which
    rel.unlink()
    monkeypatch.setattr(
        notifier_mod.shutil, "which", lambda name: "/usr/bin/pushnote-overlay"
    )
    assert resolve_overlay_bin("") == "/usr/bin/pushnote-overlay"
    monkeypatch.setattr(notifier_mod.shutil, "which", lambda name: None)
    assert resolve_overlay_bin("") is None


# ---------------------------------------------------------------------------
# popup
# ---------------------------------------------------------------------------


def test_popup_prefers_gdbus(monkeypatch):
    spawned = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            spawned.append((args, kwargs))

    monkeypatch.setattr(notifier_mod.subprocess, "Popen", FakePopen)
    n = make_notifier(mode="overlay")
    n.popup = Notifier.popup.__get__(n, Notifier)
    n.gdbus = "/usr/bin/gdbus"
    n.kdialog = "/usr/bin/kdialog"
    n.notify_send = "/usr/bin/notify-send"
    n.popup("hello", seconds=4, title="pushnote")
    assert len(spawned) == 1
    args, kwargs = spawned[0]
    assert args[0] == "/usr/bin/gdbus"
    assert args[1:3] == ["call", "--session"]
    assert "org.freedesktop.Notifications" in args
    assert "org.freedesktop.Notifications.Notify" in args
    assert args[-8:] == [
        "pushnote",
        "0",
        "",
        "pushnote",
        "hello",
        "[]",
        "{}",
        "4000",
    ]
    assert kwargs["stdin"] == notifier_mod.subprocess.DEVNULL
    assert kwargs["start_new_session"] is True


def test_recording_indicator_uses_configured_hotkey():
    from pushnote.config import PreviewConfig
    from pushnote.notifier import Notifier

    n = Notifier(PreviewConfig())
    messages: list[str] = []
    n.popup = lambda message, seconds=5, title="pushnote", _m=messages: _m.append(message)

    n.recording_indicator("Ctrl+Alt+Space")
    n.recording_indicator("")

    assert "press Ctrl+Alt+Space to stop" in messages[0]
    assert messages[1] == "● pushnote recording"
