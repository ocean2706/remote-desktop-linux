"""Input forwarder — inject keyboard/mouse events via Mutter RemoteDesktop (Wayland) or XTest (X11)."""

from dataclasses import dataclass
from enum import IntEnum
from typing import Optional

try:
    from gi.repository import GLib
    HAS_GLIB = True
except ImportError:
    HAS_GLIB = False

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


# Linux evdev pointer button codes used by org.gnome.Mutter.RemoteDesktop.Session.NotifyPointerButton
_EVDEV_BUTTON_MAP = {
    MouseButton.LEFT: 272,    # BTN_LEFT
    MouseButton.RIGHT: 273,   # BTN_RIGHT
    MouseButton.MIDDLE: 274,  # BTN_MIDDLE
}


@dataclass
class MouseEvent:
    x: int
    y: int
    button: Optional[MouseButton] = None
    pressed: bool = False


@dataclass
class KeyEvent:
    keycode: int
    pressed: bool = False


class InputForwarder:
    """Forwards mouse and keyboard events into a Wayland Mutter session or X11 display."""

    def __init__(self, display_str: str, wayland_session=None):
        self._display_str = display_str
        self._wayland = wayland_session
        self._dpy: Optional["xdisplay.Display"] = None

    def connect(self):
        """Ensure input backend is ready."""
        if self._wayland is not None and self._wayland.rd_session is not None:
            print("[input] Using GNOME Mutter RemoteDesktop (Wayland)")
            return
        if not HAS_XLIB:
            raise RuntimeError("python-xlib required for X11 input forwarding")
        if self._dpy is None:
            self._dpy = xdisplay.Display(self._display_str)

    def move_mouse(self, x: int, y: int):
        """Move the mouse cursor to absolute coordinates (x, y)."""
        if self._wayland is not None and self._wayland.rd_session is not None and HAS_GLIB:
            stream_path = self._wayland.stream_path
            if stream_path:
                try:
                    self._wayland.rd_session.call_sync(
                        "NotifyPointerMotionAbsolute",
                        GLib.Variant("(sdd)", (stream_path, float(x), float(y))),
                        0, -1, None,
                    )
                except Exception as e:
                    print(f"[input] Wayland mouse move error: {e}")
            return

        if self._dpy is None:
            return
        try:
            xtest_ext.fake_input(self._dpy, X.MotionNotify, x=int(x), y=int(y))
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Mouse move error: {e}")

    def mouse_button(self, button: MouseButton, pressed: bool):
        """Press or release a mouse button."""
        if self._wayland is not None and self._wayland.rd_session is not None and HAS_GLIB:
            try:
                if button in (MouseButton.SCROLL_UP, MouseButton.SCROLL_DOWN) and pressed:
                    step = -1 if button == MouseButton.SCROLL_UP else 1
                    self._wayland.rd_session.call_sync(
                        "NotifyPointerAxisDiscrete",
                        GLib.Variant("(ui)", (0, step)),
                        0, -1, None,
                    )
                    return
                ev_btn = _EVDEV_BUTTON_MAP.get(button)
                if ev_btn is not None:
                    self._wayland.rd_session.call_sync(
                        "NotifyPointerButton",
                        GLib.Variant("(ib)", (ev_btn, bool(pressed))),
                        0, -1, None,
                    )
            except Exception as e:
                print(f"[input] Wayland mouse button error: {e}")
            return

        if self._dpy is None:
            return
        try:
            ev_type = X.ButtonPress if pressed else X.ButtonRelease
            xtest_ext.fake_input(self._dpy, ev_type, int(button))
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Mouse button error: {e}")

    def click(self, button: MouseButton = MouseButton.LEFT):
        """Press and release a mouse button."""
        self.mouse_button(button, True)
        self.mouse_button(button, False)

    def scroll(self, direction: MouseButton):
        """Scroll in the given direction."""
        self.mouse_button(direction, True)
        if self._wayland is None:
            self.mouse_button(direction, False)

    def key_down(self, keysym_or_code: int):
        """Press a key (X11 keysym on Wayland, X11 keycode or ASCII fallback on X11)."""
        self._send_key(keysym_or_code, True)

    def key_up(self, keysym_or_code: int):
        """Release a key."""
        self._send_key(keysym_or_code, False)

    def _send_key(self, keysym_or_code: int, pressed: bool):
        if keysym_or_code <= 0:
            return
        if self._wayland is not None and self._wayland.rd_session is not None and HAS_GLIB:
            try:
                self._wayland.rd_session.call_sync(
                    "NotifyKeyboardKeysym",
                    GLib.Variant("(ub)", (int(keysym_or_code), bool(pressed))),
                    0, -1, None,
                )
            except Exception as e:
                print(f"[input] Wayland key error: {e}")
            return

        if self._dpy is None:
            return
        try:
            keycode = self._dpy.keysym_to_keycode(keysym_or_code) or keysym_or_code
            ev_type = X.KeyPress if pressed else X.KeyRelease
            xtest_ext.fake_input(self._dpy, ev_type, int(keycode))
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Key error: {e}")

    def close(self):
        if self._dpy is not None:
            try:
                self._dpy.close()
            except Exception:
                pass
            self._dpy = None
