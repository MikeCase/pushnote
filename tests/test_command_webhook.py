import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from pushnote.config import Config
from pushnote.context import Context
from pushnote.note import Note
from pushnote.sinks import SinkError, create_sink
from pushnote.sinks.anchor import HttpResult, TransportError
from pushnote.sinks.command import CommandSink
from pushnote.sinks.webhook import WebhookSink


def write_script(path: Path, body: str) -> Path:
    if sys.platform == "win32":
        body_path = path.with_name(path.name + ".py")
        body_path.write_text(
            "import os, sys\n"
            "sys.argv[0] = os.environ.get('PUSHNOTE_SCRIPT_ARGV0', sys.argv[0])\n"
            + body
            + "\n",
            encoding="utf-8",
        )
        launcher = path.with_suffix(".cmd")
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


def make_note(text="hello world", nid="n-1") -> Note:
    return Note(
        id=nid,
        created_at=datetime(2026, 12, 22, 14, 32),
        text=text,
        context=Context(
            app="Code",
            title="cli.py",
            repo="pushnote",
            branch="main",
            file="cli.py",
            cwd="/home/user/pushnote",
            timestamp="t",
            hostname="test-host",
        ),
    )


def test_command_sink_payload_and_argv(tmp_path):
    side = tmp_path / "stdin.json"
    argv_side = tmp_path / "argv.json"
    script = write_script(
        tmp_path / "hook.py",
        f"""
import json, sys
open({str(side)!r}, "w", encoding="utf-8").write(sys.stdin.read())
open({str(argv_side)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv))
""",
    )
    sink = CommandSink(command=f'{script} first "second arg"', timeout_s=5)
    note = make_note()
    assert sink.name == "command"
    assert sink.add_note(note).id == note.id
    payload = json.loads(side.read_text(encoding="utf-8"))
    assert payload["id"] == "n-1"
    assert payload["created_at"] == note.created_at.isoformat()
    assert payload["text"] == "hello world"
    assert payload["source"] == "pushnote"
    assert payload["context"] == {
        "app": "Code",
        "title": "cli.py",
        "repo": "pushnote",
        "branch": "main",
        "file": "cli.py",
        "cwd": "/home/user/pushnote",
        "timestamp": "t",
        "hostname": "test-host",
        "url": "",
        "selection": "",
    }
    assert payload["bullet"].startswith("- 14:32 — hello world\n  `pushnote`")
    argv = json.loads(argv_side.read_text(encoding="utf-8"))
    assert argv == [str(script), "first", "second arg"]


def test_command_sink_expands_home_in_executable(tmp_path, monkeypatch):
    home = tmp_path / "home"
    bindir = home / "bin"
    bindir.mkdir(parents=True)
    out = tmp_path / "hi.txt"
    script = write_script(
        bindir / "tool",
        f"import sys; open({str(out)!r},'w').write(sys.stdin.read())",
    )
    monkeypatch.setenv("HOME", str(home))
    tool = "~/bin/tool.cmd" if sys.platform == "win32" else "~/bin/tool"
    sink = CommandSink(command=f"{tool} extra", timeout_s=5)
    sink.add_note(make_note())
    assert out.is_file()


def test_command_sink_missing_binary_non_retryable(tmp_path):
    sink = CommandSink(command=str(tmp_path / "does-not-exist"))
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is False
    assert "not found" in excinfo.value.message


def test_command_sink_nonzero_retryable_and_logs_no_content(tmp_path, caplog):
    script = write_script(
        tmp_path / "fail.py",
        'import sys; sys.stdin.read(); sys.stderr.write("secret stderr text"); sys.exit(3)',
    )
    sink = CommandSink(command=str(script))
    with caplog.at_level(logging.WARNING):
        with pytest.raises(SinkError) as excinfo:
            sink.add_note(make_note("very secret transcript"))
    assert excinfo.value.retryable is True
    assert "status 3" in excinfo.value.message
    all_logs = " ".join(r.getMessage() for r in caplog.records)
    assert "rc=3" in all_logs
    assert "stderr_len=" in all_logs
    assert "very secret transcript" not in all_logs
    assert "secret stderr text" not in all_logs
    assert "very secret transcript" not in excinfo.value.message


def test_command_sink_timeout_is_retryable(tmp_path):
    script = write_script(tmp_path / "slow.py", "import time; time.sleep(5)")
    sink = CommandSink(command=str(script), timeout_s=0.1)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "timed out" in excinfo.value.message


def test_command_sink_invalid_config_non_retryable():
    with pytest.raises(SinkError) as excinfo:
        CommandSink(command="")
    assert excinfo.value.retryable is False
    with pytest.raises(SinkError) as excinfo2:
        CommandSink(command='echo "unclosed')
    assert excinfo2.value.retryable is False
    with pytest.raises(SinkError) as excinfo3:
        CommandSink(command="echo hi", timeout_s=0)
    assert excinfo3.value.retryable is False


# ---------------------------------------------------------------------------
# webhook sink
# ---------------------------------------------------------------------------


def test_webhook_sink_posts_payload_with_headers(tmp_path):
    calls = []

    def requester(method, url, headers, data, timeout):
        calls.append((method, url, headers, data, timeout))
        return HttpResult(200, "ok")

    sink = WebhookSink(
        url="https://hooks.example.test/notify",
        headers='{"Authorization":"Bearer topsecret","X-Custom":5}',
        timeout_s=4,
        requester=requester,
    )
    note = make_note()
    receipt = sink.add_note(note)
    assert receipt.id == note.id
    assert receipt.url == "https://hooks.example.test/notify"
    assert len(calls) == 1
    method, url, headers, data, timeout = calls[0]
    assert method == "POST"
    assert url == "https://hooks.example.test/notify"
    assert headers["Content-Type"] == "application/json"
    assert headers["Accept"] == "application/json"
    assert headers["Authorization"] == "Bearer topsecret"
    assert headers["X-Custom"] == "5"
    assert timeout == 4.0
    payload = json.loads(data.decode("utf-8"))
    assert payload["text"] == "hello world"
    assert payload["source"] == "pushnote"
    assert payload["bullet"].startswith("- 14:32 — hello world\n  `pushnote`")
    assert payload["context"]["repo"] == "pushnote"


@pytest.mark.parametrize("status", [201, 204])
def test_webhook_sink_accepts_any_2xx(status):
    sink = WebhookSink(
        url="http://example.test/h",
        requester=lambda *a: HttpResult(status, ""),
    )
    assert sink.add_note(make_note()).url == "http://example.test/h"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_webhook_sink_4xx_non_retryable(status, caplog):
    sink = WebhookSink(
        url="http://example.test/h",
        headers='{"Authorization":"Bearer supersecret"}',
        requester=lambda *a: HttpResult(status, '{"secret":"response-body"}'),
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(SinkError) as excinfo:
            sink.add_note(make_note("secret transcript"))
    assert excinfo.value.retryable is False
    assert f"HTTP {status}" in excinfo.value.message
    logs = " ".join(r.getMessage() for r in caplog.records)
    assert "supersecret" not in logs
    assert "secret transcript" not in logs
    assert "response-body" not in logs
    assert "supersecret" not in excinfo.value.message
    assert "secret transcript" not in excinfo.value.message


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_webhook_sink_retryable_statuses(status):
    sink = WebhookSink(
        url="http://example.test/h",
        requester=lambda *a: HttpResult(status, "body"),
    )
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert f"HTTP {status}" in excinfo.value.message


def test_webhook_sink_transport_errors_retryable():
    def boom(*a):
        raise TransportError("network error: refused", retryable=True)

    sink = WebhookSink(url="http://example.test/h", requester=boom)
    with pytest.raises(SinkError) as excinfo:
        sink.add_note(make_note())
    assert excinfo.value.retryable is True
    assert "network error" in excinfo.value.message


def test_webhook_sink_config_validation():
    with pytest.raises(SinkError) as excinfo:
        WebhookSink(url="")
    assert excinfo.value.retryable is False
    with pytest.raises(SinkError) as excinfo2:
        WebhookSink(url="ftp://example.test")
    assert excinfo2.value.retryable is False
    with pytest.raises(SinkError) as excinfo3:
        WebhookSink(url="http://example.test", headers="not json")
    assert excinfo3.value.retryable is False
    with pytest.raises(SinkError) as excinfo4:
        WebhookSink(url="http://example.test", headers='["a"]')
    assert excinfo4.value.retryable is False
    with pytest.raises(SinkError) as excinfo5:
        WebhookSink(url="http://example.test", headers='{"X": {"a": 1}}')
    assert excinfo5.value.retryable is False
    with pytest.raises(SinkError) as excinfo6:
        WebhookSink(url="http://example.test", timeout_s=0)
    assert excinfo6.value.retryable is False


def test_payload_includes_url_and_selection():
    from pushnote.sinks.payload import note_payload

    note = make_note()
    note.context.url = "https://example.com/page"
    note.context.selection = "hello\nworld"
    payload = note_payload(note)
    assert payload["context"]["url"] == "https://example.com/page"
    assert payload["context"]["selection"] == "hello\nworld"
    assert "url `https://example.com/page`" in payload["bullet"]
    assert "  > hello\n  > world\n" in payload["bullet"]


def test_command_and_webhook_via_instance_factory(tmp_path):
    out = tmp_path / "out.json"
    script = write_script(
        tmp_path / "sink.py",
        f"import sys; open({str(out)!r},'w',encoding='utf-8').write(sys.stdin.read())",
    )
    cfg = Config(
        sink="cmd",
        sinks={
            "cmd": {
                "type": "command",
                "label": "Cmd",
                "enabled": True,
                "command": str(script),
                "timeout_s": 5,
            }
        },
    )
    sink = create_sink(cfg)
    assert isinstance(sink, CommandSink)
    assert sink.timeout_s == 5.0
    sink.add_note(make_note())
    assert json.loads(out.read_text(encoding="utf-8"))["source"] == "pushnote"

    seen = {}

    def requester(method, url, headers, data, timeout):
        seen["url"] = url
        return HttpResult(200, "")

    cfg2 = Config(
        sink="hook",
        sinks={
            "hook": {
                "type": "webhook",
                "label": "Hook",
                "enabled": True,
                "url": "http://example.test/x",
                "headers": '{"X-Token":"abc"}',
                "timeout_s": 3,
            }
        },
    )
    from pushnote.sinks.webhook import WebhookSink as WH

    wsink = WH(
        url=cfg2.sinks["hook"]["url"],
        headers=cfg2.sinks["hook"]["headers"],
        timeout_s=cfg2.sinks["hook"]["timeout_s"],
        requester=requester,
    )
    assert isinstance(wsink, WebhookSink)
    wsink.add_note(make_note())
    assert seen["url"] == "http://example.test/x"
