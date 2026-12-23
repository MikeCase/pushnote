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


def test_context_run_passes_utf8_encoding(monkeypatch):
    import pushnote.context as ctx_mod

    captured = {}

    class CP:
        returncode = 0
        stdout = "ok — · …"

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return CP()

    monkeypatch.setattr(ctx_mod.subprocess, "run", fake_run)
    assert ctx_mod._run(["git", "status"]) == "ok — · …"
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"


def test_clipboard_text_codec_roundtrip():
    import pushnote.context as ctx_mod

    for text in ("", "hello", "em—dash · dot … ellipsis", "日本語"):
        raw = ctx_mod._encode_clipboard_text(text)
        assert raw.endswith(b"\x00\x00")
        assert ctx_mod._decode_clipboard_text(raw) == text
    assert ctx_mod._decode_clipboard_text(b"a\x00b\x00\x00\x00") == "ab"
    assert ctx_mod._decode_clipboard_text(b"") == ""
    assert ctx_mod._decode_clipboard_text(b"a\x00\xff") == "a"


def test_is_own_window_pid():
    import pushnote.context as ctx_mod

    assert ctx_mod._is_own_window_pid(100, 100) is True
    assert ctx_mod._is_own_window_pid(0, 100, 100) is True
    assert ctx_mod._is_own_window_pid(200, 100, 300) is False
    assert ctx_mod._is_own_window_pid(100, 0) is False
    assert ctx_mod._is_own_window_pid(None, 100, "100") is True
    assert ctx_mod._is_own_window_pid(100, "bogus") is False


def test_windows_capture_skips_while_hotkey_modifiers_held():
    import pushnote.context as ctx_mod

    now = [0.0]

    def clock():
        return now[0]

    def sleep(dt):
        now[0] += dt

    sent = []
    result = ctx_mod._capture_selection_via_copy(
        key_down=lambda vk: vk == 0x11,
        clipboard_text=lambda: "original",
        sequence=lambda: 1,
        send_copy=lambda: sent.append(1),
        set_clipboard_text=lambda text: None,
        clock=clock,
        sleep=sleep,
        modifier_wait=0.05,
        poll_interval=0.01,
    )
    assert result == ""
    assert sent == []
    assert now[0] >= 0.05


def test_windows_capture_copies_and_restores_previous_text():
    import pushnote.context as ctx_mod

    clipboard = {"value": "previous — text"}
    seq = [10]
    restored = []

    def send_copy():
        clipboard["value"] = "new · selection …"
        seq[0] += 1

    def set_clipboard(text):
        restored.append(text)

    now = [0.0]
    result = ctx_mod._capture_selection_via_copy(
        key_down=lambda vk: False,
        clipboard_text=lambda: clipboard["value"],
        sequence=lambda: seq[0],
        send_copy=send_copy,
        set_clipboard_text=set_clipboard,
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
        copy_wait=0.05,
    )
    assert result == "new · selection …"
    assert restored == ["previous — text"]


def test_windows_capture_returns_empty_when_clipboard_unchanged():
    import pushnote.context as ctx_mod

    now = [0.0]
    restored = []
    result = ctx_mod._capture_selection_via_copy(
        key_down=lambda vk: False,
        clipboard_text=lambda: "keep me",
        sequence=lambda: 5,
        send_copy=lambda: None,
        set_clipboard_text=lambda text: restored.append(text),
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
        copy_wait=0.05,
        poll_interval=0.01,
    )
    assert result == ""
    assert restored == []
    assert now[0] >= 0.05


def test_windows_capture_leaves_selection_without_original_text():
    import pushnote.context as ctx_mod

    clipboard = {"value": ""}
    seq = [1]
    restored = []

    def send_copy():
        clipboard["value"] = "copied selection"
        seq[0] += 1

    result = ctx_mod._capture_selection_via_copy(
        key_down=lambda vk: False,
        clipboard_text=lambda: clipboard["value"],
        sequence=lambda: seq[0],
        send_copy=send_copy,
        set_clipboard_text=lambda text: restored.append(text),
        clock=lambda: 0.0,
        sleep=lambda dt: None,
        copy_wait=0.05,
    )
    assert result == "copied selection"
    assert restored == []


def test_windows_capture_caps_huge_clipboard_text():
    import pushnote.context as ctx_mod

    big = "a" * 5000
    clipboard = {"value": "original"}
    seq = [1]
    restored = []

    def send_copy():
        clipboard["value"] = big
        seq[0] += 1

    result = ctx_mod._capture_selection_via_copy(
        key_down=lambda vk: False,
        clipboard_text=lambda: clipboard["value"],
        sequence=lambda: seq[0],
        send_copy=send_copy,
        set_clipboard_text=lambda text: restored.append(text),
        clock=lambda: 0.0,
        sleep=lambda dt: None,
        copy_wait=0.05,
    )
    assert result == "a" * ctx_mod._MAX_CLIPBOARD_SELECTION_CHARS
    assert restored == ["original"]


def test_windows_selection_skips_when_pushnote_foreground(monkeypatch):
    import pushnote.context as ctx_mod

    class FakeBackend:
        def __init__(self):
            self.active_pid = "unset"
            self.copied = False

        def foreground_is_own(self, active_pid=None):
            self.active_pid = active_pid
            return True

        def key_down(self, vk):
            raise AssertionError("modifier wait must not run when skipped")

        def read_clipboard_text(self):
            raise AssertionError("clipboard must not be read when skipped")

        def clipboard_sequence(self):
            raise AssertionError("clipboard must not be read when skipped")

        def send_copy(self):
            self.copied = True

        def write_clipboard_text(self, text):
            raise AssertionError("clipboard must not be written when skipped")

    backend = FakeBackend()
    monkeypatch.setattr(ctx_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(ctx_mod, "_win32_selection_backend", lambda: backend)
    assert ctx_mod._windows_read_selection(pid=4242) == ""
    assert backend.active_pid == 4242
    assert backend.copied is False


def test_windows_selection_uses_backend_and_restores(monkeypatch):
    import pushnote.context as ctx_mod

    class FakeBackend:
        def __init__(self):
            self.active_pid = "unset"
            self.clipboard = "previous text"
            self.seq = 3
            self.restored = []

        def foreground_is_own(self, active_pid=None):
            self.active_pid = active_pid
            return False

        def key_down(self, vk):
            return False

        def read_clipboard_text(self):
            return self.clipboard

        def clipboard_sequence(self):
            return self.seq

        def send_copy(self):
            self.clipboard = "selected — text"
            self.seq += 1

        def write_clipboard_text(self, text):
            self.restored.append(text)
            return True

    backend = FakeBackend()
    monkeypatch.setattr(ctx_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(ctx_mod, "_win32_selection_backend", lambda: backend)
    assert ctx_mod._windows_read_selection(pid=7) == "selected — text"
    assert backend.active_pid == 7
    assert backend.restored == ["previous text"]


def test_windows_read_primary_selection_delegates(monkeypatch):
    import pushnote.context as ctx_mod

    calls = []

    def boom(*args, **kwargs):
        raise AssertionError("X11 selection path must not run on Windows")

    monkeypatch.setattr(ctx_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(
        ctx_mod,
        "_windows_read_selection",
        lambda pid=None: calls.append(pid) or "win sel",
    )
    monkeypatch.setattr(ctx_mod, "_read_primary_xlib", boom)
    monkeypatch.setattr(ctx_mod, "_read_primary_xsel", boom)
    assert ctx_mod.read_primary_selection(pid=99) == "win sel"
    assert calls == [99]


def test_selection_provider_windows_passes_pid_and_caps(monkeypatch):
    import pushnote.context as ctx_mod

    seen = []
    long = "é" * 1200

    def fake_reader(**kwargs):
        seen.append(kwargs)
        return long

    monkeypatch.setattr(ctx_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(ctx_mod, "read_primary_selection", fake_reader)
    result = ctx_mod.selection_provider({"app": "code", "_win_pid": 4321})
    assert seen == [{"pid": 4321}]
    assert result == {"selection": "é" * 1000 + "…"}
    assert ctx_mod.selection_provider({"app": "pushnote"}) == {}
    assert ctx_mod.selection_provider({"app": "pushnote-overlay", "_win_pid": 4321}) == {}
    assert len(seen) == 1
    ctx_mod.selection_provider({"app": "code"})
    assert seen[-1] == {}


def test_read_primary_selection_falls_back_to_xsel_when_xlib_empty(monkeypatch):
    import sys
    import types

    import pushnote.context as ctx_mod

    monkeypatch.setattr(ctx_mod, "_is_windows", lambda: False)
    monkeypatch.setitem(sys.modules, "Xlib", types.SimpleNamespace())
    calls = []
    monkeypatch.setattr(ctx_mod, "_read_primary_xlib", lambda timeout=0.3: "")
    monkeypatch.setattr(
        ctx_mod,
        "_read_primary_xsel",
        lambda timeout_ms=300: calls.append(timeout_ms) or "from xsel",
    )
    assert ctx_mod.read_primary_selection(0.2) == "from xsel"
    assert calls == [200]

    monkeypatch.setattr(ctx_mod, "_read_primary_xlib", lambda timeout=0.3: "from xlib")
    assert ctx_mod.read_primary_selection(0.2) == "from xlib"
    assert calls == [200]

    def boom_xlib(timeout=0.3):
        raise RuntimeError("xlib failed")

    monkeypatch.setattr(ctx_mod, "_read_primary_xlib", boom_xlib)
    assert ctx_mod.read_primary_selection(0.2) == "from xsel"
    assert calls == [200, 200]
