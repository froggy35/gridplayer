"""Fullscreen across every monitor (Windows), tested against a fake user32."""

from types import SimpleNamespace

import pytest

from gridplayer.player.managers import window_state as ws_module
from gridplayer.player.managers.window_state import WindowStateManager
from gridplayer.utils import win32_span
from gridplayer.utils.win32_span import (
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    SW_SHOWMAXIMIZED,
    SWP_FRAMECHANGED,
    WINDOWPLACEMENT,
    WS_OVERLAPPEDWINDOW,
)

NORMAL_STYLE = 0x16CF0000  # visible, clip children/siblings, overlapped window


class FakeUser32:
    """Two 1920x1080 monitors side by side."""

    def __init__(self, show_cmd=1, fail_set_pos=False):
        self.style = NORMAL_STYLE
        self.placement = WINDOWPLACEMENT()
        self.placement.showCmd = show_cmd
        self.placement.rcNormalPosition.left = 100
        self.placement.rcNormalPosition.right = 900
        self.calls = []
        self.fail_set_pos = fail_set_pos

    def get_style(self, hwnd):
        return self.style

    def set_style(self, hwnd, style):
        self.calls.append(("style", style))
        self.style = style

    def get_placement(self, hwnd):
        return self.placement

    def set_placement(self, hwnd, placement):
        self.calls.append(("placement", placement.showCmd))

    def set_pos(self, hwnd, x, y, cx, cy, flags):
        if self.fail_set_pos:
            raise OSError("SetWindowPos failed")
        self.calls.append(("pos", (x, y, cx, cy), bool(flags & SWP_FRAMECHANGED)))

    def metric(self, index):
        return {
            SM_XVIRTUALSCREEN: 0,
            SM_YVIRTUALSCREEN: 0,
            SM_CXVIRTUALSCREEN: 3840,
            SM_CYVIRTUALSCREEN: 1080,
        }[index]


# --- the Win32 side ---


def test_span_covers_both_monitors_without_a_frame():
    api = FakeUser32()

    win32_span.span(42, api.get_placement(42), api=api)

    assert api.style & WS_OVERLAPPEDWINDOW == 0  # frame gone
    assert api.style & 0x10000000  # still visible
    assert ("pos", (0, 0, 3840, 1080), True) in api.calls


def test_unspan_gives_everything_back_in_order():
    api = FakeUser32()
    state = win32_span.span(42, api.get_placement(42), api=api)
    api.calls.clear()

    win32_span.unspan(state, api=api)

    assert api.style == NORMAL_STYLE
    kinds = [c[0] for c in api.calls]
    assert kinds == ["style", "placement", "pos"]
    assert api.calls[-1][2] is True  # frame recalculated


def test_maximized_window_comes_back_maximized():
    api = FakeUser32(show_cmd=SW_SHOWMAXIMIZED)
    state = win32_span.span(42, api.get_placement(42), api=api)

    assert state.was_maximized
    win32_span.unspan(state, api=api)
    assert ("placement", SW_SHOWMAXIMIZED) in api.calls


def test_failed_move_puts_the_frame_back():
    api = FakeUser32(fail_set_pos=True)

    with pytest.raises(OSError, match="SetWindowPos failed"):
        win32_span.span(42, api.get_placement(42), api=api)

    assert api.style == NORMAL_STYLE


def test_virtual_screen_from_the_system():
    assert win32_span.virtual_screen_rect(api=FakeUser32()) == (0, 0, 3840, 1080)


# --- the window manager side ---


class FakeWindow:
    def __init__(self, state="normal"):
        self.state = state
        self.calls = []

    def isFullScreen(self):
        return self.state == "fullscreen"

    def isMaximized(self):
        return self.state == "maximized"

    def showNormal(self):
        self.calls.append("showNormal")
        self.state = "normal"

    def showFullScreen(self):
        self.calls.append("showFullScreen")
        self.state = "fullscreen"

    def showMaximized(self):
        self.calls.append("showMaximized")
        self.state = "maximized"

    def saveGeometry(self):
        return b"geometry-before"

    def winId(self):
        return 42


@pytest.fixture
def manager(mocker):
    api = FakeUser32()
    mocker.patch.object(ws_module.env, "IS_WINDOWS", True)
    mocker.patch.object(win32_span, "_default_api", api)

    window = FakeWindow()
    m = SimpleNamespace(
        _all_screens=None,
        _all_screens_was_fullscreen=False,
        _pre_all_screens_geometry=None,
        _ctx=SimpleNamespace(is_maximized_pre_fullscreen=False),
        _log=mocker.Mock(),
        parent=lambda: window,
    )
    m.cmd_fullscreen_all_screens = lambda: (
        WindowStateManager.cmd_fullscreen_all_screens(m)
    )
    return SimpleNamespace(m=m, window=window, api=api)


def test_toggle_on_and_off(manager):
    manager.m.cmd_fullscreen_all_screens()
    assert manager.m._all_screens is not None
    assert ("pos", (0, 0, 3840, 1080), True) in manager.api.calls

    manager.m.cmd_fullscreen_all_screens()
    assert manager.m._all_screens is None
    assert manager.api.style == NORMAL_STYLE


def test_from_plain_fullscreen_and_back_to_it(manager):
    manager.window.state = "fullscreen"

    manager.m.cmd_fullscreen_all_screens()
    # Qt's fullscreen is left first, so Qt restores its own frame
    assert manager.window.calls == ["showNormal"]

    manager.m.cmd_fullscreen_all_screens()
    assert manager.window.calls[-1] == "showFullScreen"


def test_from_maximized_remembers_it(manager):
    manager.window.state = "maximized"
    manager.api.placement.showCmd = SW_SHOWMAXIMIZED

    manager.m.cmd_fullscreen_all_screens()
    assert manager.window.calls == ["showNormal"]
    assert manager.m._all_screens.was_maximized

    manager.m.cmd_fullscreen_all_screens()
    assert ("placement", SW_SHOWMAXIMIZED) in manager.api.calls


def test_f_key_leaves_it_too(manager):
    manager.m.cmd_fullscreen_all_screens()

    WindowStateManager.cmd_fullscreen(manager.m)

    assert manager.m._all_screens is None
    assert manager.api.style == NORMAL_STYLE


def test_failure_leaves_the_window_as_it_was(manager):
    manager.api.fail_set_pos = True
    manager.window.state = "fullscreen"

    manager.m.cmd_fullscreen_all_screens()

    assert manager.m._all_screens is None
    assert manager.api.style == NORMAL_STYLE
    assert manager.window.state == "fullscreen"


def test_saved_playlist_keeps_the_window_from_before(manager):
    manager.m.cmd_fullscreen_all_screens()

    state = WindowStateManager.window_state(manager.m)

    assert state.is_fullscreen is False
    assert state.is_maximized is False
    assert state.geometry == "Z2VvbWV0cnktYmVmb3Jl"  # b"geometry-before"


def test_nothing_happens_off_windows(manager, mocker):
    mocker.patch.object(ws_module.env, "IS_WINDOWS", False)

    manager.m.cmd_fullscreen_all_screens()

    assert manager.m._all_screens is None
    assert manager.api.calls == []
    assert ws_module.is_multiple_screens() is False


def test_grid_is_told_about_the_monitors(manager, mocker):
    mocker.patch.object(ws_module, "screen_columns", return_value=2)

    manager.m.cmd_fullscreen_all_screens()
    assert manager.m._ctx.span_columns == 2

    manager.m.cmd_fullscreen_all_screens()
    assert manager.m._ctx.span_columns == 1


def test_grid_is_not_left_split_after_a_failure(manager, mocker):
    mocker.patch.object(ws_module, "screen_columns", return_value=2)
    manager.api.fail_set_pos = True

    manager.m.cmd_fullscreen_all_screens()

    assert manager.m._ctx.span_columns == 1
