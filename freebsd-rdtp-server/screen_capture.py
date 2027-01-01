"""FreeBSD X11 screen capture using python-xlib GetImage."""

import threading
from dataclasses import dataclass
from typing import Optional

try:
    from Xlib import X
    from Xlib import display as xdisplay
    from Xlib.error import ConnectionClosedError
    HAS_XLIB = True
except ImportError:
    HAS_XLIB = False
    ConnectionClosedError = OSError  # type: ignore

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


@dataclass
class CaptureResult:
    width: int
    height: int
    data: bytes
    format: str = "rgb24"


class MutterWaylandSession:
    """Stub for API parity with Linux rdp_server.py; FreeBSD uses X11 ScreenCapture."""

    def __init__(self, dbus_addr: Optional[str] = None):
        self.dbus_addr = dbus_addr
        self.rd_session = None
        self.stream_path = None

    def start(self):
        raise RuntimeError("MutterWaylandSession is not used on FreeBSD; use X11/Xvfb")

    def capture(self) -> Optional[CaptureResult]:
        return None

    def stop(self):
        pass


class ScreenCapture:
    """Captures X11 screen frames on FreeBSD via python-xlib."""

    def __init__(self, display_str: str, width: int = 1920, height: int = 1080):
        self._display_str = display_str
        self.target_width = width
        self.target_height = height
        self._dpy: Optional["xdisplay.Display"] = None
        self._screen = None
        self._lock = threading.Lock()

    @property
    def wayland_session(self):
        return None

    def connect(self):
        if not HAS_XLIB:
            raise RuntimeError("py-python-xlib is required on FreeBSD")
        if self._dpy is not None:
            return
        self._dpy = xdisplay.Display(self._display_str)
        screen_num = 0
        if ":" in self._display_str:
            try:
                screen_num = int(self._display_str.split(":")[1].split(".")[0])
            except (ValueError, IndexError):
                pass
        screens = self._dpy.screen_count()
        self._screen = self._dpy.screen(screen_num if screen_num < screens else 0).root

    def capture(self) -> Optional[CaptureResult]:
        with self._lock:
            if self._dpy is None or self._screen is None:
                return None
            try:
                geo = self._screen.get_geometry()
                w, h = int(geo.width), int(geo.height)
                img = self._screen.get_image(0, 0, w, h, X.ZPixmap, 0xFFFFFFFF)
                raw = img.data if isinstance(img.data, (bytes, bytearray)) else bytes(img.data)
                if HAS_PIL and len(raw) >= w * h * 4:
                    mode = "BGRX" if self._dpy.image_byte_order == 0 else "RGBX"
                    rgb = Image.frombytes("RGB", (w, h), raw[:w * h * 4], "raw", mode).tobytes()
                else:
                    pix = memoryview(raw[:w * h * 4])
                    out = bytearray(w * h * 3)
                    out[0::3] = pix[2::4]
                    out[1::3] = pix[1::4]
                    out[2::3] = pix[0::4]
                    rgb = bytes(out)
                return CaptureResult(width=w, height=h, data=rgb)
            except (ConnectionClosedError, OSError):
                self._dpy = None
                return None

    def close(self):
        if self._dpy is not None:
            try:
                self._dpy.close()
            except Exception:
                pass
            self._dpy = None
