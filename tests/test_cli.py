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
