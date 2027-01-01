"""Input forwarder — inject keyboard/mouse events into the target display.

Matches Windows RDP behavior: when you connect via /console or attach to a
session, your input goes DIRECTLY into that session's event stream — not into
a separate virtual desktop. Your mouse cursor appears on THEIR screen.

Implementation: XTest extension (XInput extension would be better but Test is universal)
"""

import struct
import threading
from dataclasses import dataclass
from enum import IntEnum, auto
from typing import Optional, Tuple

try:
    from Xlib import display as xdisplay
    from Xlib.ext import test as xtest_ext
    from Xlib.X import ButtonPressMask, ButtonReleaseMask, EnterWindowMask, LeaveWindowMask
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


@dataclass
class MouseEvent:
    x: int
    y: int
    button: Optional[MouseButton] = None      # None = move (no click)
    pressed: bool = False                     # True = press, False = release


@dataclass
class KeyEvent:
    keycode: int                              # X11 keycodes (not scancodes!)
    pressed: bool = False                     # True = down, False = up


class InputForwarder:
    """Forwards mouse and keyboard events into an X session.

    Uses XTest extension which is available on virtually every X server.
    This is the same technique RDP uses — it injects events at the same level
    as physical input devices.
    """

    def __init__(self, display_str: str):
        if not HAS_XLIB:
            raise RuntimeError("python-xlib required for input forwarding")

        self._display_str = display_str
        self._dpy: Optional[xdisplay.Display] = None

    def connect(self):
        """Open X connection (shared with capture usually, but separate here for clarity)."""
        if self._dpy and not self._dpy.closed():
            return
        self._dpy = xdisplay.Display(self._display_str)

    def move_mouse(self, x: int, y: int):
        """Move the mouse cursor to (x, y) on the target display."""
        if not self._dpy or self._dpy.closed():
            return
        try:
            # XTest uses absolute coordinates relative to root window
            # First set pointer position via XWarpPointer for visibility
            screen = self._dpy.screen().root
            screen.warp_pointer(x, y)
            # Then use XTestFakeMotionEvent for the actual injection
            xtest_ext.fake_input(
                self._dpy, xtest_ext.ButtonPress,  # "button" is just a type hint here
                x=x, y=y,
                root=screen
            )
        except Exception as e:
            print(f"[input] Mouse move error: {e}")

    def click(self, button: MouseButton = MouseButton.LEFT):
        """Press and release a mouse button."""
        if not self._dpy or self._dpy.closed():
            return
        try:
            xtest_ext.fake_input(self._dpy, xtest_ext.ButtonPress, int(button))
            self._dpy.sync()  # ensure it's processed before release
            xtest_ext.fake_input(self._dpy, xtest_ext.ButtonRelease, int(button))
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Click error: {e}")

    def scroll(self, direction: MouseButton):
        """Scroll in the given direction (SCROLL_UP/DOWN/LEFT/RIGHT)."""
        # XTest doesn't have native scroll events; we simulate with button presses.
        # The target application usually interprets these correctly.
        if not self._dpy or self._dpy.closed():
            return
        try:
            xtest_ext.fake_input(self._dpy, xtest_ext.ButtonPress, int(direction))
            self._dpy.sync()
            xtest_ext.fake_input(self._dpy, xtest_ext.ButtonRelease, int(direction))
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Scroll error: {e}")

    def key_down(self, keycode: int):
        """Press a key (down event)."""
        if not self._dpy or self._dpy.closed():
            return
        try:
            xtest_ext.fake_input(self._dpy, xtest_ext.KeyPress, keycode)
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Key down error: {e}")

    def key_up(self, keycode: int):
        """Release a key (up event)."""
        if not self._dpy or self._dpy.closed():
            return
        try:
            xtest_ext.fake_input(self._dpy, xtest_ext.KeyRelease, keycode)
            self._dpy.sync()
        except Exception as e:
            print(f"[input] Key up error: {e}")

    def send_key_sequence(self, text: str):
        """Send a sequence of characters as key events.

        Converts ASCII/UTF-8 to X11 keycodes via Keysym translation.
        Falls back to scancode-style for non-printable chars.
        """
        if not self._dpy or self._dpy.closed():
            return
        try:
            from Xlib.atom import Atom
            # Convert text to keysyms, then to keycodes
            for char in text:
                sym = self._dpy.keycode_to_keysym(
                    self._dpy.char2keycode(ord(char))[0], 0
                )
                if sym != 0:
                    keycode = self._dpy.keysym_to_keycode(sym)
                    if keycode:
                        self.key_down(keycode)
                        self.key_up(keycode)
        except Exception as e:
            print(f"[input] Key sequence error: {e}")

    def close(self):
        """Close X connection."""
        if self._dpy and not self._dpy.closed():
            self._dpy.close()
            self._dpy = None


# ── X11 keycode mapping helpers (simplified) ────────────────────────────────
# Full implementation would include a complete scancode → keysym → keycode table.

def ascii_to_keycode(dpy, char: str) -> int:
    """Convert an ASCII character to its X11 keycode."""
    if not dpy or dpy.closed():
        return 0
    try:
        codes = dpy.char2keycode(ord(char))
        return codes[0] if codes else 0
    except Exception:
        return 0
