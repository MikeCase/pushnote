from pushnote import cli


def test_status_prints_outbox_counts(monkeypatch, capsys):
    calls = []

    def fake_request(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return {
            "ok": True,
            "state": "idle",
            "last": None,
            "outbox": {"pending": 2, "delivered": 1, "failed": 1},
        }

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "state: idle" in out
    assert "outbox: 2 pending, 1 failed" in out
    assert calls[0][0] == "status"


def test_retry_prints_requeued_and_passes_id(monkeypatch, capsys):
    calls = []

    def fake_request(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return {
            "ok": True,
            "requeued": 2,
            "outbox": {"pending": 2, "delivered": 1, "failed": 0},
        }

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["retry"]) == 0
    out = capsys.readouterr().out
    assert "requeued 2 note(s)" in out
    assert "outbox: 2 pending, 0 failed" in out
    assert calls[0] == ("retry", {"timeout": 2.0})

    assert cli.main(["retry", "--id", "7"]) == 0
    assert calls[1] == ("retry", {"timeout": 2.0, "id": 7})


def test_retry_reports_daemon_error(monkeypatch, capsys):
    def fake_request(cmd, **kwargs):
        return {"ok": False, "error": "unknown command: retry"}

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["retry"]) == 1
    err = capsys.readouterr().err
    assert "unknown command: retry" in err


def test_config_get_prints_pretty_json(monkeypatch, capsys):
    import json

    sample = {
        "ok": True,
        "config": {"sink": "notecraft", "sinks": {}},
        "meta": {"version": "0.1.0"},
    }
    calls = []

    def fake_request(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return sample

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["config", "get"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out) == sample
    assert "\n  " in out  # pretty-printed
    assert calls[0][0] == "config.get"


def test_config_get_reports_error(monkeypatch, capsys):
    def fake_request(cmd, **kwargs):
        return {"ok": False, "error": "standalone daemon"}

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["config", "get"]) == 1
    assert "standalone daemon" in capsys.readouterr().err


def test_config_set_reads_stdin_and_posts_config(monkeypatch, capsys):
    import io
    import json

    posted = {}

    def fake_request(cmd, **kwargs):
        posted["cmd"] = cmd
        posted["config"] = kwargs.get("config")
        return {"ok": True, "config": kwargs.get("config"), "applied": {}}

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO('{"sink": "markdown"}'))
    assert cli.main(["config", "set"]) == 0
    assert posted == {"cmd": "config.set", "config": {"sink": "markdown"}}
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_sinks_prints_instances_and_types(monkeypatch, capsys):
    def fake_request(cmd, **kwargs):
        return {
            "ok": True,
            "configured": "notecraft",
            "available": ["anchor", "command", "markdown", "notecraft", "webhook"],
            "instances": [
                {
                    "id": "notecraft",
                    "type": "notecraft",
                    "label": "Notecraft",
                    "enabled": True,
                    "default": True,
                },
                {
                    "id": "md2",
                    "type": "markdown",
                    "label": "Archive",
                    "enabled": False,
                    "default": False,
                },
            ],
        }

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["sinks"]) == 0
    out = capsys.readouterr().out
    assert "default: notecraft" in out
    assert "notecraft  type=notecraft  label='Notecraft'  [enabled, default]" in out
    assert "md2  type=markdown  label='Archive'  [disabled]" in out
    assert "available types: anchor, command, markdown, notecraft, webhook" in out


def test_doctor_prints_sink_types_and_plugins(tmp_path, monkeypatch, capsys):
    cfg_path = tmp_path / "config.toml"
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "doctor_plugin.py").write_text(
        "from pushnote.sinks import register\n"
        "@register('doctorplug', label='Doctor Plug', fields=[])\n"
        "class DoctorPlug:\n"
        "    name = 'doctorplug'\n"
        "    def add_note(self, note):\n"
        "        from pushnote.sinks import Receipt\n"
        "        return Receipt(id=note.id)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PUSHNOTE_PLUGINS_DIR", str(plugins))
    monkeypatch.setattr(cli.paths, "config_path", lambda: cfg_path)
    monkeypatch.setattr(cli, "_tcp_reachable", lambda url: True)
    monkeypatch.setattr(cli, "_default_source", lambda: "test-source")
    monkeypatch.setattr(cli, "_cuda_device_count", lambda: "0")
    monkeypatch.setattr(cli, "_model_cache_info", lambda model: (None, None))
    monkeypatch.setattr(cli, "_which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    import pushnote.models as models_mod
    import pushnote.sinks.notecraft as notecraft_mod

    monkeypatch.setattr(notecraft_mod, "resolve_notecraft_cli", lambda: None)

    monkeypatch.setattr(
        models_mod,
        "is_model_cached",
        lambda model, cache_dir=None: model in ("large-v3-turbo", "small"),
    )
    monkeypatch.setattr(
        models_mod, "hf_hub_cache_dir", lambda cache_dir=None: tmp_path / "hub"
    )

    def no_daemon(cmd, **kwargs):
        raise cli.ipc.IpcError("not running")

    monkeypatch.setattr(cli.ipc, "request", no_daemon)
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "sink=markdown enabled=markdown" in out
    types_line = next(
        line for line in out.splitlines() if line.startswith("sink types:")
    )
    for type_id in (
        "markdown",
        "notecraft",
        "anchor",
        "command",
        "webhook",
        "doctorplug",
    ):
        assert type_id in types_line
    plugins_line = next(
        line for line in out.splitlines() if line.startswith("plugins:")
    )
    assert str(plugins) in plugins_line
    assert "loaded type(s), 1 file(s)" in plugins_line
    models_line = next(line for line in out.splitlines() if line.startswith("models:"))
    assert (
        models_line == "models: large-v3-turbo [cached], distil-large-v3 [missing], "
        "medium [missing], small [cached]"
    )
    keep_line = next(
        line for line in out.splitlines() if line.startswith("audio keep_dir:")
    )
    assert "pushnote" in keep_line.lower()
    assert "audio" in keep_line.lower()
    assert "[keep_audio=false]" in keep_line
    assert "hotkey: Meta+Alt+N" in out


def test_last_prints_audio_path_when_present(monkeypatch, capsys):
    def fake_request(cmd, **kwargs):
        return {
            "ok": True,
            "note": {
                "created_at": "2026-12-22T14:32:00-06:00",
                "text": "hello",
                "sink": "markdown",
                "where": {"path": "/tmp/daily.md"},
                "context": {},
                "audio_path": "/tmp/kept/2026-12-22_143200_abcd1234.wav",
            },
        }

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["last"]) == 0
    out = capsys.readouterr().out
    assert "audio: /tmp/kept/2026-12-22_143200_abcd1234.wav" in out

    def fake_no_audio(cmd, **kwargs):
        return {
            "ok": True,
            "note": {
                "created_at": "t",
                "text": "hello",
                "sink": "markdown",
                "where": {"path": "/tmp/daily.md"},
                "context": {},
                "audio_path": None,
            },
        }

    monkeypatch.setattr(cli.ipc, "request", fake_no_audio)
    assert cli.main(["last"]) == 0
    assert "audio:" not in capsys.readouterr().out


def test_last_does_not_print_selection_or_url(monkeypatch, capsys):
    def fake_request(cmd, **kwargs):
        return {
            "ok": True,
            "note": {
                "created_at": "2026-12-22T14:32:00-06:00",
                "text": "hello",
                "sink": "markdown",
                "where": {"path": "/tmp/daily.md"},
                "context": {
                    "repo": "pushnote",
                    "url": "https://example.com/private",
                    "selection": "very secret selected text",
                },
                "audio_path": None,
            },
        }

    monkeypatch.setattr(cli.ipc, "request", fake_request)
    assert cli.main(["last"]) == 0
    out = capsys.readouterr().out
    assert "repo=pushnote" in out
    assert "very secret selected text" not in out
    assert "example.com/private" not in out
