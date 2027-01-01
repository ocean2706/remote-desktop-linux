"""FreeBSD X11 input forwarder via XTest."""

from enum import IntEnum
from typing import Optional

try:
    from Xlib import X
    from Xlib import display as xdisplay
    from Xlib.ext import test as xtest_ext
    HAS_XLIB = True
except ImportError:
    HAS_XLIB = False


class MouseButton(IntEnum):
    LEFT = 1
    MIDDLE = 2
    RIGHT = 3
    SCROLL_UP = 4
    SCROLL_DOWN = 5
    SCROLL_LEFT = 6
    SCROLL_RIGHT = 7


class InputForwarder:
    def __init__(self, display_str: str, wayland_session=None):
        self._display_str = display_str
        self._dpy: Optional["xdisplay.Display"] = None

    def connect(self):
        if not HAS_XLIB:
            raise RuntimeError("py-python-xlib required for X11 input forwarding")
        if self._dpy is None:
            self._dpy = xdisplay.Display(self._display_str)

    def move_mouse(self, x: int, y: int):
        if self._dpy is None:
            return
        xtest_ext.fake_input(self._dpy, X.MotionNotify, x=int(x), y=int(y))
        self._dpy.sync()

    def mouse_button(self, button: MouseButton, pressed: bool):
        if self._dpy is None:
            return
        ev_type = X.ButtonPress if pressed else X.ButtonRelease
        xtest_ext.fake_input(self._dpy, ev_type, int(button))
        self._dpy.sync()

    def key_down(self, keysym_or_code: int):
        self._send_key(keysym_or_code, True)

    def key_up(self, keysym_or_code: int):
        self._send_key(keysym_or_code, False)

    def _send_key(self, keysym_or_code: int, pressed: bool):
        if self._dpy is None or keysym_or_code <= 0:
            return
        keycode = self._dpy.keysym_to_keycode(keysym_or_code) or keysym_or_code
        ev_type = X.KeyPress if pressed else X.KeyRelease
        xtest_ext.fake_input(self._dpy, ev_type, int(keycode))
        self._dpy.sync()

    def close(self):
        if self._dpy is not None:
            try:
                self._dpy.close()
            except Exception:
                pass
            self._dpy = None
