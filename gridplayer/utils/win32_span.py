"""Fullscreen across every monitor, on Windows.

Qt's own fullscreen covers one screen, and a Qt window stretched over more
than one stops counting as fullscreen to Qt, which then leaves it without
its frame and without a way back. So this goes around Qt the way Windows
itself documents it: take the frame off with the window style, put the
window over the whole virtual screen, and later give the style and the
window placement back exactly as they were.

The window is never re-created, which matters: the video outputs are
drawn into its child windows, and a new native window would leave them
painting into handles that no longer exist.

Every call goes through an ``api`` object so the logic can be tested away
from Windows; it defaults to the real user32.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass

GWL_STYLE = -16
WS_OVERLAPPEDWINDOW = 0x00CF0000  # caption, frame, system menu, min/max box

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020
SWP_NOOWNERZORDER = 0x0200

HWND_TOP = 0

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SW_SHOWMAXIMIZED = 3

_log = logging.getLogger(__name__)


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


@dataclass
class SpanState:
    hwnd: int
    style: int
    placement: WINDOWPLACEMENT

    @property
    def was_maximized(self) -> bool:
        return self.placement.showCmd == SW_SHOWMAXIMIZED


class _User32:
    """The handful of user32 calls needed, with their signatures set."""

    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        # the Ptr variants only exist as functions in 64-bit user32
        get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        long_ptr = ctypes.c_ssize_t

        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = long_ptr
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, long_ptr]
        set_long.restype = long_ptr

        user32.GetWindowPlacement.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(WINDOWPLACEMENT),
        ]
        user32.GetWindowPlacement.restype = wintypes.BOOL
        user32.SetWindowPlacement.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(WINDOWPLACEMENT),
        ]
        user32.SetWindowPlacement.restype = wintypes.BOOL

        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        self._user32 = user32
        self._get_long = get_long
        self._set_long = set_long

    def get_style(self, hwnd: int) -> int:
        return self._get_long(wintypes.HWND(hwnd), GWL_STYLE)

    def set_style(self, hwnd: int, style: int) -> None:
        self._set_long(wintypes.HWND(hwnd), GWL_STYLE, style)

    def get_placement(self, hwnd: int) -> WINDOWPLACEMENT:
        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not self._user32.GetWindowPlacement(
            wintypes.HWND(hwnd), ctypes.byref(placement)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return placement

    def set_placement(self, hwnd: int, placement: WINDOWPLACEMENT) -> None:
        self._user32.SetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(placement))

    def set_pos(self, hwnd: int, x: int, y: int, cx: int, cy: int, flags: int) -> None:
        if not self._user32.SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(HWND_TOP), x, y, cx, cy, flags
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def metric(self, index: int) -> int:
        return self._user32.GetSystemMetrics(index)


_default_api = None


def _api(api=None):
    global _default_api
    if api is not None:
        return api
    if _default_api is None:
        _default_api = _User32()
    return _default_api


def virtual_screen_rect(api=None) -> tuple[int, int, int, int]:
    """x, y, width, height of the area every monitor together covers."""

    api = _api(api)
    return (
        api.metric(SM_XVIRTUALSCREEN),
        api.metric(SM_YVIRTUALSCREEN),
        api.metric(SM_CXVIRTUALSCREEN),
        api.metric(SM_CYVIRTUALSCREEN),
    )


def get_placement(hwnd: int, api=None) -> WINDOWPLACEMENT:
    """Where the window is now, to come back to later.

    Read before a maximized window is restored, so it is maximized again
    on the way back.
    """

    return _api(api).get_placement(hwnd)


def span(hwnd: int, placement: WINDOWPLACEMENT, api=None) -> SpanState:
    """Take the frame off and cover every monitor."""

    api = _api(api)

    style = api.get_style(hwnd)
    state = SpanState(hwnd=hwnd, style=style, placement=placement)

    x, y, width, height = virtual_screen_rect(api)
    if width <= 0 or height <= 0:
        raise OSError("no virtual screen to cover")

    api.set_style(hwnd, style & ~WS_OVERLAPPEDWINDOW)
    try:
        api.set_pos(hwnd, x, y, width, height, SWP_NOOWNERZORDER | SWP_FRAMECHANGED)
    except OSError:
        # put the frame back rather than leave a stranded borderless window
        unspan(state, api)
        raise

    return state


def unspan(state: SpanState, api=None) -> None:
    """Give the window its frame, size and place back."""

    api = _api(api)

    api.set_style(state.hwnd, state.style)
    api.set_placement(state.hwnd, state.placement)
    try:
        api.set_pos(
            state.hwnd,
            0,
            0,
            0,
            0,
            SWP_NOMOVE
            | SWP_NOSIZE
            | SWP_NOZORDER
            | SWP_NOOWNERZORDER
            | SWP_FRAMECHANGED,
        )
    except OSError:
        _log.warning("Could not refresh the window frame", exc_info=True)
