"""FreeBSD display handler — detects X11 displays and manages Xvfb."""

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Optional, Tuple

from config import ServerConfig


class DisplayNotFoundError(Exception):
    """Raised when no display server can be found and headless is False."""


class HeadlessGnomeSession:
    """Fallback wrapper on FreeBSD using Xvfb + optional window manager."""

    def __init__(self, session_name: str, width: int = 1400, height: int = 1050):
        self.session_name = session_name
        self.width = width
        self.height = height
        self._xvfb = XvfbManager(width=width, height=height, depth=24)
        self.dbus_addr: Optional[str] = None

    def start(self) -> str:
        return self._xvfb.start()

    def stop(self):
        self._xvfb.stop()


class XvfbManager:
    """Spawn and manage an Xvfb instance on FreeBSD."""

    def __init__(self, width: int = 1920, height: int = 1080, depth: int = 24):
        self.width = width
        self.height = height
        self.depth = depth
        self._proc: Optional[subprocess.Popen] = None
        self._display_number: Optional[int] = None

    @property
    def display(self) -> Optional[str]:
        return f":{self._display_number}" if self._display_number is not None else None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc else None

    def start(self) -> str:
        for disp_num in range(90, 100):
            if not Path(f"/tmp/.X{disp_num}-lock").exists():
                self._display_number = disp_num
                break
        else:
            raise RuntimeError("No free X display slot found in :90-:99 range")

        display_str = f":{self._display_number}"
        cmd = [
            "Xvfb", display_str,
            "-screen", "0", f"{self.width}x{self.height}x{self.depth}",
            "-nolisten", "tcp",
            "-noreset",
        ]
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
        )
        lock_path = Path(f"/tmp/.X{self._display_number}-lock")
        for _ in range(50):
            if self._proc.poll() is not None:
                raise RuntimeError(f"Xvfb crashed immediately (exit {self._proc.returncode})")
            if lock_path.exists():
                break
            time.sleep(0.05)
        return display_str

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            self._proc.wait(timeout=2)
            lock_path = Path(f"/tmp/.X{self._display_number}-lock")
            if lock_path.exists():
                try:
                    lock_path.unlink()
                except OSError:
                    pass
            self._proc = None


def find_existing_display() -> Tuple[Optional[str], Optional[int]]:
    disp = os.environ.get("DISPLAY")
    if disp and Path(f"/tmp/.X11-unix/X{disp.lstrip(':')}").exists():
        return disp, 0
    xdir = Path("/tmp/.X11-unix")
    if xdir.exists():
        for sock in sorted(xdir.iterdir()):
            if sock.name.startswith("X") and sock.name[1:].isdigit():
                return f":{sock.name[1:]}", 0
    return None, None


def probe_display(config: ServerConfig) -> Tuple[Optional[str], Optional[int]]:
    if config.display and Path(f"/tmp/.X11-unix/X{config.display.lstrip(':')}").exists():
        return config.display, 0
    detected_disp, detected_pid = find_existing_display()
    if detected_disp:
        return detected_disp, detected_pid
    if config.headless:
        return None, None
    raise DisplayNotFoundError("No X11 display found and --headless was not specified.")


def detect_any_x_server() -> bool:
    disp, _ = find_existing_display()
    return disp is not None
