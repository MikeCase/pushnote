from pushnote.context import (
    Context,
    extract_filename,
    git_info,
    is_terminal,
    parse_active_window,
    parse_window_props,
    take_snapshot,
)

ACTIVE_FIXTURE = "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3a00007\n"

PROPS_FIXTURE = """_NET_WM_NAME(UTF8_STRING) = "client.py - pushnote - Visual Studio Code"
WM_NAME(STRING) = "old title"
WM_CLASS(STRING) = "code", "Code"
_NET_WM_PID(CARDINAL) = 12345
"""

PROPS_FALLBACK_FIXTURE = """WM_NAME(STRING) = "notes.md - Obsidian"
WM_CLASS(STRING) = "obsidian", "Obsidian"
"""


def test_parse_active_window():
    assert parse_active_window(ACTIVE_FIXTURE) == "0x3a00007"


def test_parse_active_window_not_found():
    assert parse_active_window("_NET_ACTIVE_WINDOW:  not found.\n") is None
    assert parse_active_window("") is None


def test_parse_window_props_prefers_net_wm_name():
    info = parse_window_props(PROPS_FIXTURE)
    assert info["title"] == "client.py - pushnote - Visual Studio Code"
    assert info["instance"] == "code"
    assert info["cls"] == "Code"
    assert info["app"] == "Code"
    assert info["pid"] == 12345


def test_parse_window_props_falls_back_to_wm_name():
    info = parse_window_props(PROPS_FALLBACK_FIXTURE)
    assert info["title"] == "notes.md - Obsidian"
    assert info["app"] == "Obsidian"
    assert "pid" not in info


def test_parse_window_props_handles_empty_and_garbage():
    assert parse_window_props("") == {}
    assert parse_window_props("_NET_WM_NAME:  not found.\n") == {}


def test_extract_filename():
    assert extract_filename("client.py - pushnote - Visual Studio Code") == "client.py"
    assert extract_filename("notes.md — Obsidian") == "notes.md"
    assert extract_filename("*main.py (~/code/x) - Code") == "main.py"
    assert extract_filename("Konsole") == ""
    assert extract_filename("user@host: ~/repo — Konsole") == ""
    assert extract_filename("Google Chrome") == ""


def test_is_terminal():
    assert is_terminal("konsole")
    assert is_terminal("Konsole")
    assert is_terminal("gnome-terminal-server")
    assert is_terminal("Alacritty")
    assert not is_terminal("Code")
    assert not is_terminal("")


def test_provider_failure_isolation():
    def bad_provider(data):
        raise RuntimeError("boom")

    def good_provider(data):
        return {"repo": "pushnote", "branch": "main", "ignored": ""}

    ctx = take_snapshot(providers=[bad_provider, good_provider])
    assert ctx.repo == "pushnote"
    assert ctx.branch == "main"
    assert ctx.timestamp
    assert ctx.hostname


def test_provider_chain_enriches_data():
    seen = {}

    def first(data):
        return {"app": "Code", "title": "client.py - pushnote - Code"}

    def second(data):
        seen["app"] = data["app"]
        return {"cwd": "/home/someone/project"}

    ctx = take_snapshot(providers=[first, second])
    assert seen["app"] == "Code"
    assert ctx.app == "Code"
    assert ctx.title == "client.py - pushnote - Code"
    assert ctx.cwd == "/home/someone/project"


def test_provider_raising_never_escapes():
    def bad(data):
        raise ValueError("nope")

    ctx = take_snapshot(providers=[bad])
    assert isinstance(ctx, Context)
    assert ctx.repo == ""


def test_git_info_outside_repo(tmp_path):
    assert git_info(str(tmp_path)) == {}


def test_git_info_inside_repo(tmp_path):
    import subprocess

    subprocess.run(["git", "init", "-q", "-b", "feature-x"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "init",
        ],
        cwd=tmp_path,
        check=True,
    )
    info = git_info(str(tmp_path))
    assert info["repo"] == tmp_path.name
    assert info["branch"] == "feature-x"


# ---------------------------------------------------------------------------
# selection provider / browser url provider
# ---------------------------------------------------------------------------


def test_default_providers_include_selection():
    from pushnote.context import DEFAULT_PROVIDERS, selection_provider

    assert selection_provider in DEFAULT_PROVIDERS


def test_selection_provider_reads_strips_and_caps(monkeypatch):
    import pushnote.context as ctx_mod

    calls = []

    def fake_reader():
        calls.append(1)
        return "  hello\nworld  "

    monkeypatch.setattr(ctx_mod, "read_primary_selection", fake_reader)
    assert ctx_mod.selection_provider({"app": "Code"}) == {"selection": "hello\nworld"}
    assert calls == [1]

    monkeypatch.setattr(ctx_mod, "read_primary_selection", lambda: "   \n\t ")
    assert ctx_mod.selection_provider({"app": "Code"}) == {}

    long_text = "a" * 1200
    monkeypatch.setattr(ctx_mod, "read_primary_selection", lambda: long_text)
    result = ctx_mod.selection_provider({"app": "Code"})
    assert result["selection"] == "a" * 1000 + "…"
    assert len(result["selection"]) == 1001

    def boom():
        raise RuntimeError("xlib exploded with secret selection")

    monkeypatch.setattr(ctx_mod, "read_primary_selection", boom)
    assert ctx_mod.selection_provider({"app": "Code"}) == {}


def test_selection_provider_skips_pushnote_windows(monkeypatch):
    import pushnote.context as ctx_mod

    called = []
    monkeypatch.setattr(
        ctx_mod, "read_primary_selection", lambda: called.append(1) or "secret"
    )
    assert ctx_mod.selection_provider({"app": "pushnote-overlay"}) == {}
    assert ctx_mod.selection_provider({"_wm_class": "Pushnote"}) == {}
    assert ctx_mod.selection_provider({"app": "Code"}) == {"selection": "secret"}
    assert len(called) == 1


def test_xsel_fallback_reader(monkeypatch):
    import pushnote.context as ctx_mod

    monkeypatch.setattr(
        ctx_mod.shutil,
        "which",
        lambda name: "/usr/bin/xsel" if name == "xsel" else None,
    )

    class CP:
        returncode = 0
        stdout = b"from xsel \xff"
        stderr = b""

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return CP()

    monkeypatch.setattr(ctx_mod.subprocess, "run", fake_run)
    assert ctx_mod._read_primary_xsel(300) == "from xsel \ufffd"
    assert calls[0][1:] == ["-p", "-o", "-t", "300"]

    monkeypatch.setattr(ctx_mod.shutil, "which", lambda name: None)
    assert ctx_mod._read_primary_xsel() == ""


class FakeBridgeHolder:
    def __init__(self, latest_value=None, raises=False):
        self.value = latest_value
        self.raises = raises
        self.calls = 0

    def latest(self):
        self.calls += 1
        if self.raises:
            raise RuntimeError("bridge down")
        return self.value


def test_browser_url_provider_matching_and_freshness():
    import time

    from pushnote.context import browser_url_provider, is_browser_window

    for data in (
        {"app": "brave-browser"},
        {"app": "Brave"},
        {"_wm_class": "chromium"},
        {"app": "google-chrome"},
        {"app": "firefox"},
        {"app": "firefox-esr"},
        {"_wm_instance": "librewolf"},
        {"app": "vivaldi-stable"},
        {"app": "Microsoft Edge"},
        {"title": "Example — Brave"},
        {"title": "Example - Mozilla Firefox"},
        {"title": "Page - Chromium"},
    ):
        assert is_browser_window(data), data
    for data in (
        {"app": "Code", "title": "cli.py - Code"},
        {"app": "Obsidian", "title": "notes.md - Obsidian"},
        {"app": "zenity"},
        {"app": "konsole", "title": "bash — Konsole"},
        {"app": "", "title": ""},
    ):
        assert not is_browser_window(data), data

    now = time.time()
    bridge = FakeBridgeHolder(
        {"url": "https://example.com/page", "title": "x", "ts": now}
    )
    provider = browser_url_provider(bridge)
    assert provider({"app": "brave-browser"}) == {"url": "https://example.com/page"}
    assert bridge.calls == 1
    # Non-browser active window: no URL even though bridge has a fresh one.
    assert provider({"app": "Code", "title": "cli.py - Code"}) == {}
    assert bridge.calls == 1  # short-circuits before reading bridge

    stale = FakeBridgeHolder(
        {"url": "https://old.example/", "title": "old", "ts": now - 90000}
    )
    assert browser_url_provider(stale)({"app": "firefox"}) == {}

    assert browser_url_provider(FakeBridgeHolder(None))({"app": "firefox"}) == {}
    assert (
        browser_url_provider(FakeBridgeHolder({"url": "   ", "ts": now}))(
            {"app": "firefox"}
        )
        == {}
    )
    assert browser_url_provider(FakeBridgeHolder(raises=True))({"app": "firefox"}) == {}
    assert browser_url_provider(None)({"app": "firefox"}) == {}
