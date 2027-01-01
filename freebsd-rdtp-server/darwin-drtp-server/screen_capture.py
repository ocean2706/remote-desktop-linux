"""Darwin (macOS) screen capture using CoreGraphics (Quartz)."""

from dataclasses import dataclass
from typing import Optional

try:
    import Quartz
    HAS_QUARTZ = True
except ImportError:
    HAS_QUARTZ = False


@dataclass
class CaptureResult:
    width: int
    height: int
    data: bytes
    format: str = "rgb24"


class MutterWaylandSession:
    def __init__(self, dbus_addr: Optional[str] = None):
        self.dbus_addr = dbus_addr
        self.rd_session = None
        self.stream_path = None

    def start(self):
        raise RuntimeError("MutterWaylandSession is not used on Darwin")

    def capture(self) -> Optional[CaptureResult]:
        return None

    def stop(self):
        pass


class ScreenCapture:
    """Captures the main macOS display via CGDisplayCreateImage."""

    def __init__(self, display_str: str = "quartz:0", width: int = 1920, height: int = 1080):
        self._display_str = display_str
        self.target_width = width
        self.target_height = height
        self._display_id = None

    @property
    def wayland_session(self):
        return None

    def connect(self):
        if not HAS_QUARTZ:
            raise RuntimeError("pyobjc-framework-Quartz is required on macOS")
        self._display_id = Quartz.CGMainDisplayID()

    def capture(self) -> Optional[CaptureResult]:
        if not HAS_QUARTZ or self._display_id is None:
            return None
        cg_img = Quartz.CGDisplayCreateImage(self._display_id)
        if cg_img is None:
            return None
        w = Quartz.CGImageGetWidth(cg_img)
        h = Quartz.CGImageGetHeight(cg_img)
        bpr = Quartz.CGImageGetBytesPerRow(cg_img)
        prov = Quartz.CGImageGetDataProvider(cg_img)
        raw = bytes(Quartz.CGDataProviderCopyData(prov))
        # CoreGraphics BGRA -> RGB24
        out = bytearray(w * h * 3)
        for y in range(h):
            row = memoryview(raw)[y * bpr:y * bpr + w * 4]
            dst = y * w * 3
            out[dst:dst + w * 3:3] = row[2::4]
            out[dst + 1:dst + w * 3:3] = row[1::4]
            out[dst + 2:dst + w * 3:3] = row[0::4]
        return CaptureResult(width=w, height=h, data=bytes(out))

    def close(self):
        self._display_id = None
