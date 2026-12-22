from pushnote import focus


def test_parse_active_window():
    assert (
        focus.parse_active_window("_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3a00007\n")
        == "0x3a00007"
    )
    assert focus.parse_active_window("0x1a00003") == "0x1a00003"
    assert focus.parse_active_window("") is None
    assert focus.parse_active_window("no window here") is None


def test_activate_window_rejects_bad_ids():
    assert focus.activate_window(None) is False
    assert focus.activate_window("") is False
    assert focus.activate_window("not-hex") is False
    assert focus.activate_window("0x0") is False


def test_restore_focus_never_raises():
    assert focus.restore_focus(None) is False
