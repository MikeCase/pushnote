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
