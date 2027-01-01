"""Screen capture backends: GNOME Mutter ScreenCast (PipeWire/Wayland) and X11 fallback."""

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, GLib, Gst
    Gst.init(None)
    HAS_GST_GIO = True
except Exception:
    HAS_GST_GIO = False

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
    """Raw capture output — tightly packed RGB24 pixels + dimensions."""
    width: int
    height: int
    data: bytes
    format: str = "rgb24"


def _ensure_session_dbus_env():
    """Ensure DBUS_SESSION_BUS_ADDRESS is set for systemd/SSH sessions."""
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return
    bus_path = Path(f"/run/user/{os.getuid()}/bus")
    if bus_path.exists():
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_path}"


class MutterWaylandSession:
    """Paired Mutter RemoteDesktop + ScreenCast PipeWire capture session."""

    def __init__(self, dbus_addr: Optional[str] = None):
        self._dbus_addr = dbus_addr
        self._bus = None
        self._rd_sess = None
        self._sc_sess = None
        self._stream_path: Optional[str] = None
        self._node_id: Optional[int] = None
        self._pipeline = None
        self._appsink = None
        self._lock = threading.Lock()
        self.width: int = 0
        self.height: int = 0
        self.last_frame: Optional[CaptureResult] = None

    @property
    def stream_path(self) -> Optional[str]:
        return self._stream_path

    @property
    def rd_session(self):
        return self._rd_sess

    def start(self):
        if not HAS_GST_GIO:
            raise RuntimeError("PyGObject / GStreamer 1.0 not available")

        if self._dbus_addr:
            self._bus = Gio.DBusConnection.new_for_address_sync(
                self._dbus_addr,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None, None,
            )
        else:
            _ensure_session_dbus_env()
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

        rd_proxy = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.RemoteDesktop",
            "/org/gnome/Mutter/RemoteDesktop",
            "org.gnome.Mutter.RemoteDesktop", None,
        )
        rd_path = rd_proxy.call_sync("CreateSession", None, Gio.DBusCallFlags.NONE, -1, None).unpack()[0]
        self._rd_sess = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.RemoteDesktop", rd_path,
            "org.gnome.Mutter.RemoteDesktop.Session", None,
        )
        sid = self._rd_sess.get_cached_property("SessionId").unpack()

        sc_proxy = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.ScreenCast",
            "/org/gnome/Mutter/ScreenCast",
            "org.gnome.Mutter.ScreenCast", None,
        )
        sc_path = sc_proxy.call_sync(
            "CreateSession",
            GLib.Variant("(a{sv})", ({"remote-desktop-session-id": GLib.Variant("s", sid)},)),
            Gio.DBusCallFlags.NONE, -1, None,
        ).unpack()[0]
        self._sc_sess = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.ScreenCast", sc_path,
            "org.gnome.Mutter.ScreenCast.Session", None,
        )

        # Find the active monitor connector via Mutter DisplayConfig
        dc_proxy = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", None,
        )
        state = dc_proxy.call_sync("GetCurrentState", None, Gio.DBusCallFlags.NONE, -1, None).unpack()
        monitors = state[1]
        if not monitors:
            raise RuntimeError("No active monitors reported by Mutter DisplayConfig")
        connector = monitors[0][0][0]

        self._stream_path = self._sc_sess.call_sync(
            "RecordMonitor",
            GLib.Variant("(sa{sv})", (connector, {"cursor-mode": GLib.Variant("u", 1)})),
            Gio.DBusCallFlags.NONE, -1, None,
        ).unpack()[0]

        stream_proxy = Gio.DBusProxy.new_sync(
            self._bus, Gio.DBusProxyFlags.NONE, None,
            "org.gnome.Mutter.ScreenCast", self._stream_path,
            "org.gnome.Mutter.ScreenCast.Stream", None,
        )

        loop = GLib.MainLoop()
        node_box = [None]

        def on_signal(_proxy, _sender, sig_name, params):
            if sig_name == "PipeWireStreamAdded":
                node_box[0] = int(params.unpack()[0])
                loop.quit()

        stream_proxy.connect("g-signal", on_signal)
        self._rd_sess.call_sync("Start", None, Gio.DBusCallFlags.NONE, -1, None)
        GLib.timeout_add(3000, loop.quit)
        loop.run()

        if node_box[0] is None:
            self.stop()
            raise RuntimeError("Timed out waiting for PipeWireStreamAdded from Mutter")

        self._node_id = node_box[0]
        launch = (
            f"pipewiresrc path={self._node_id} do-timestamp=true ! "
            "videoconvert ! video/x-raw,format=RGB ! "
            "appsink name=sink max-buffers=1 drop=true sync=false"
        )
        self._pipeline = Gst.parse_launch(launch)
        self._appsink = self._pipeline.get_by_name("sink")
        ret = self._pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            self.stop()
            raise RuntimeError("Failed to start GStreamer pipewiresrc pipeline")

    def capture(self, timeout_ns: int = 500_000_000) -> Optional[CaptureResult]:
        with self._lock:
            if not self._appsink:
                return None
            sample = self._appsink.emit("try-pull-sample", timeout_ns)
            if sample is None:
                return None

            caps = sample.get_caps().get_structure(0)
            w = int(caps.get_value("width"))
            h = int(caps.get_value("height"))
            self.width, self.height = w, h

            buf = sample.get_buffer()
            ok, mapinfo = buf.map(Gst.MapFlags.READ)
            if not ok:
                return None
            try:
                raw = bytes(mapinfo.data)
            finally:
                buf.unmap(mapinfo)

            row_bytes = w * 3
            expected = row_bytes * h
            if len(raw) == expected:
                res = CaptureResult(width=w, height=h, data=raw)
                self.last_frame = res
                return res

            # GStreamer video/x-raw RGB rows are often 4-byte aligned
            stride = len(raw) // h if h > 0 else row_bytes
            if stride >= row_bytes and stride * h <= len(raw):
                packed = bytearray(expected)
                for y in range(h):
                    src_off = y * stride
                    dst_off = y * row_bytes
                    packed[dst_off:dst_off + row_bytes] = raw[src_off:src_off + row_bytes]
                res = CaptureResult(width=w, height=h, data=bytes(packed))
                self.last_frame = res
                return res

            res = CaptureResult(width=w, height=h, data=raw[:expected])
            self.last_frame = res
            return res

    def stop(self):
        with self._lock:
            if self._pipeline is not None:
                try:
                    self._pipeline.set_state(Gst.State.NULL)
                except Exception:
                    pass
                self._pipeline = None
                self._appsink = None
            if self._rd_sess is not None:
                try:
                    self._rd_sess.call_sync("Stop", None, Gio.DBusCallFlags.NONE, -1, None)
                except Exception:
                    pass
                self._rd_sess = None
                self._sc_sess = None


class ScreenCapture:
    """Captures screen frames via GNOME Mutter PipeWire (Wayland) or X11 GetImage."""

    def __init__(self, display_str: str, width: int = 1920, height: int = 1080):
        self._display_str = display_str
        self.target_width = width
        self.target_height = height
        self._dpy: Optional["xdisplay.Display"] = None
        self._screen = None
        self._wayland: Optional[MutterWaylandSession] = None
        self._lock = threading.Lock()

    @property
    def wayland_session(self) -> Optional[MutterWaylandSession]:
        return self._wayland

    @property
    def last_frame(self) -> Optional[CaptureResult]:
        return self._wayland.last_frame if self._wayland is not None else None

    def connect(self):
        """Connect to Mutter Wayland ScreenCast if available, otherwise X11."""
        if HAS_GST_GIO and self._try_connect_wayland():
            return

        if not HAS_XLIB:
            raise RuntimeError("Neither Mutter PipeWire/GStreamer nor python-xlib is available")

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

    def _try_connect_wayland(self) -> bool:
        try:
            sess = MutterWaylandSession()
            sess.start()
            self._wayland = sess
            print("[capture] Connected via GNOME Mutter ScreenCast (PipeWire/Wayland)")
            return True
        except Exception as e:
            print(f"[capture] Mutter Wayland ScreenCast unavailable ({e}); trying X11 fallback")
            self._wayland = None
            return False

    def capture(self) -> Optional[CaptureResult]:
        """Take one screen capture. Returns None if not connected or no new frame."""
        if self._wayland is not None:
            return self._wayland.capture()

        with self._lock:
            if self._dpy is None or self._screen is None:
                return None
            try:
                geo = self._screen.get_geometry()
                w, h = int(geo.width), int(geo.height)
                img = self._screen.get_image(0, 0, w, h, X.ZPixmap, 0xFFFFFFFF)
                raw = img.data if isinstance(img.data, (bytes, bytearray)) else bytes(img.data)
                rgb = _ximage_to_rgb24(raw, w, h, getattr(img, "bits_per_pixel", 32), self._dpy.image_byte_order)
                return CaptureResult(width=w, height=h, data=rgb)
            except (ConnectionClosedError, OSError) as e:
                print(f"[capture] X connection closed: {e}")
                self._dpy = None
                return None
            except Exception as e:
                print(f"[capture] X error during capture: {e}")
                return None

    def close(self):
        if self._wayland is not None:
            self._wayland.stop()
            self._wayland = None
        if self._dpy is not None:
            try:
                self._dpy.close()
            except Exception:
                pass
            self._dpy = None


def _ximage_to_rgb24(raw: bytes, w: int, h: int, bpp: int, byte_order: int) -> bytes:
    """Convert X11 ZPixmap bytes (BGRX/BGRA/RGB24) into tightly packed RGB24."""
    if bpp == 32 or len(raw) >= w * h * 4:
        if HAS_PIL:
            mode = "BGRX" if byte_order == 0 else "RGBX"
            return Image.frombytes("RGB", (w, h), raw[:w * h * 4], "raw", mode).tobytes()
        pix = memoryview(raw[:w * h * 4])
        out = bytearray(w * h * 3)
        if byte_order == 0:  # LSBFirst -> B, G, R, X
            out[0::3] = pix[2::4]
            out[1::3] = pix[1::4]
            out[2::3] = pix[0::4]
        else:
            out[0::3] = pix[1::4]
            out[1::3] = pix[2::4]
            out[2::3] = pix[3::4]
        return bytes(out)

    expected = w * h * 3
    if byte_order == 0 and len(raw) >= expected:
        pix = memoryview(raw[:expected])
        out = bytearray(expected)
        out[0::3] = pix[2::3]
        out[1::3] = pix[1::3]
        out[2::3] = pix[0::3]
        return bytes(out)
    return raw[:expected]
