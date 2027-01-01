"""Darwin (macOS) input forwarder via CoreGraphics CGEvents."""

from enum import IntEnum

try:
    import Quartz
    HAS_QUARTZ = True
except ImportError:
    HAS_QUARTZ = False


class MouseButton(IntEnum):
    LEFT = 1
    MIDDLE = 2
    RIGHT = 3
    SCROLL_UP = 4
    SCROLL_DOWN = 5
    SCROLL_LEFT = 6
    SCROLL_RIGHT = 7


class InputForwarder:
    def __init__(self, display_str: str = "quartz:0", wayland_session=None):
        self._display_str = display_str
        self._last_x = 0.0
        self._last_y = 0.0

    def connect(self):
        if not HAS_QUARTZ:
            raise RuntimeError("pyobjc-framework-Quartz is required on macOS")

    def move_mouse(self, x: int, y: int):
        if not HAS_QUARTZ:
            return
        self._last_x, self._last_y = float(x), float(y)
        ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (self._last_x, self._last_y), 0)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def mouse_button(self, button: MouseButton, pressed: bool):
        if not HAS_QUARTZ:
            return
        pos = (self._last_x, self._last_y)
        if button == MouseButton.LEFT:
            ev_type = Quartz.kCGEventLeftMouseDown if pressed else Quartz.kCGEventLeftMouseUp
            btn = Quartz.kCGMouseButtonLeft
        elif button == MouseButton.RIGHT:
            ev_type = Quartz.kCGEventRightMouseDown if pressed else Quartz.kCGEventRightMouseUp
            btn = Quartz.kCGMouseButtonRight
        else:
            ev_type = Quartz.kCGEventOtherMouseDown if pressed else Quartz.kCGEventOtherMouseUp
            btn = Quartz.kCGMouseButtonCenter
        ev = Quartz.CGEventCreateMouseEvent(None, ev_type, pos, btn)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def key_down(self, keycode: int):
        if HAS_QUARTZ and keycode > 0:
            ev = Quartz.CGEventCreateKeyboardEvent(None, int(keycode) & 0xFF, True)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def key_up(self, keycode: int):
        if HAS_QUARTZ and keycode > 0:
            ev = Quartz.CGEventCreateKeyboardEvent(None, int(keycode) & 0xFF, False)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def close(self):
        pass
