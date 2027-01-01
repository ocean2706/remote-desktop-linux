"""Display handler — detects running displays, spawns Xvfb when needed.

This module decides where we're actually drawing:
  - Real X/Wayland server (if one is running)
  - Xvfb virtual framebuffer (when headless or no display detected)

It also handles the "console" vs "virtual" distinction that mirrors Windows RDP:
  console = what's on the physical monitor (tty7 / real :0 output)
  virtual = a separate X session we own entirely
"""

import os
import signal
import subprocess
import threading
from pathlib import Path
from typing import Optional, Tuple

from config import ServerConfig


class DisplayNotFoundError(Exception):
    """Raised when no display server can be found and headless is False."""


class HeadlessGnomeSession:
    """Spawn and manage a headless GNOME Shell (--headless --virtual-monitor) session."""

    def __init__(self, session_name: str, width: int = 1400, height: int = 1050):
        self.session_name = session_name
        self.width = width
        self.height = height
        self._proc: Optional[subprocess.Popen] = None
        self.dbus_addr: Optional[str] = None

    def start(self) -> str:
        import time
        runtime_dir = Path(f"/tmp/linuxrdp-gnome-{self.session_name}")
        runtime_dir.mkdir(parents=True, exist_ok=True)
        bus_socket = runtime_dir / "bus"
        if bus_socket.exists():
            bus_socket.unlink()

        env = os.environ.copy()
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_socket}"
        env["XDG_SESSION_TYPE"] = "wayland"

        # Copy-on-Write overlay for $HOME so concurrent sessions share the base
        # profile without single-instance lock collisions (e.g. browser locks).
        self._overlay_merged: Optional[Path] = None
        real_home = Path.home()
        ov_root = runtime_dir / "overlay"
        upper = ov_root / "upper"
        work = ov_root / "work"
        merged = ov_root / "merged"
        for d in (upper, work, merged):
            d.mkdir(parents=True, exist_ok=True)
        mount_res = subprocess.run(
            ["sudo", "-n", "mount", "-t", "overlay", "overlay",
             "-o", f"lowerdir={real_home},upperdir={upper},workdir={work}",
             str(merged)],
            capture_output=True,
        )
        if mount_res.returncode == 0:
            self._overlay_merged = merged
            env["HOME"] = str(merged)

        cmd = [
            "dbus-daemon", "--session", f"--address=unix:path={bus_socket}", "--fork"
        ]
        subprocess.run(cmd, env=env, check=True)

        self._proc = subprocess.Popen(
            ["gnome-shell", "--headless", "--virtual-monitor", f"{self.width}x{self.height}"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.dbus_addr = f"unix:path={bus_socket}"

        for _ in range(60):
            if self._proc.poll() is not None:
                raise RuntimeError(f"gnome-shell --headless exited ({self._proc.returncode})")
            res = subprocess.run(
                ["gdbus", "introspect", "--session", "--dest", "org.gnome.Mutter.ScreenCast",
                 "--object-path", "/org/gnome/Mutter/ScreenCast"],
                env=env, capture_output=True,
            )
            if res.returncode == 0:
                return self.dbus_addr
            time.sleep(0.25)

        self.stop()
        raise RuntimeError("Timed out waiting for headless gnome-shell Mutter ScreenCast")

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            self._proc = None
        if getattr(self, "_overlay_merged", None):
            subprocess.run(["sudo", "-n", "umount", "-l", str(self._overlay_merged)], capture_output=True)
            self._overlay_merged = None


class XvfbManager:
    """Spawn and manage an Xvfb instance for headless operation.

    Tracks the subprocess so we can kill it on shutdown.
    """

    def __init__(self, width: int = 1920, height: int = 1080, depth: int = 24):
        self.width = width
        self.height = height
        self.depth = depth
        self._proc: Optional[subprocess.Popen] = None
        self._display_number: Optional[int] = None

    @property
    def display(self) -> Optional[str]:
        """Return X display string like ':99' or None."""
        if self._display_number is not None:
            return f":{self._display_number}"
        return None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc else None

    def start(self) -> str:
        """Start Xvfb and return the display string (:NN)."""
        # Find a free display number — try 90-99 range to avoid conflicts
        for disp_num in range(90, 100):
            lock_path = Path(f"/tmp/.X{disp_num}-lock")
            if not lock_path.exists():
                self._display_number = disp_num
                break
        else:
            raise RuntimeError("No free X display slot found in :90-:99 range")

        display_str = f":{self._display_number}"
        cmd = [
            "Xvfb", display_str,
            "-screen", "0", f"{self.width}x{self.height}x{self.depth}",
            "-nolisten", "tcp",    # we talk via our own protocol, not X TCP
            "-noreset",
        ]

        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # so it survives if parent dies
        )

        # Give Xvfb a moment to initialize and create its lock file
        import time
        lock_path = Path(f"/tmp/.X{self._display_number}-lock")
        for _ in range(50):          # up to ~2.5 sec
            if self._proc.poll() is not None:
                raise RuntimeError(f"Xvfb crashed immediately (exit {self._proc.returncode})")
            if lock_path.exists():
                break
            time.sleep(0.05)

        return display_str

    def stop(self):
        """Kill the Xvfb subprocess."""
        if self._proc and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            self._proc.wait(timeout=2)
            # Clean up lock file
            lock_path = Path(f"/tmp/.X{self._display_number}-lock")
            if lock_path.exists():
                try:
                    lock_path.unlink()
                except OSError:
                    pass
            self._proc = None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None


def _handle_xwayland_auth() -> Optional[str]:
    """Handle Xauthority for mutter/Xwayland setups.

    Modern GNOME under Wayland uses a special auth file instead of ~/.Xauthority.
    python-xlib needs a proper .Xauthority file to connect.

    Returns the display string if we successfully set up auth, None otherwise.
    """
    # Look for mutter's Xwayland auth cookie (e.g. /run/user/1000/.mutter-Xwaylandauth.XXXXX)
    user_dir = Path(f"/run/user/{os.getuid()}")
    if not user_dir.exists():
        return None

    # Find the mutter Xwayland auth file (globally unique name pattern)
    for f in sorted(user_dir.iterdir()):
        name = str(f.name)
        if "mutter-Xwaylandauth" in name:
            # Copy it to ~/.Xauthority so python-xlib can use it
            xauth_dst = Path.home() / ".Xauthority"
            try:
                import shutil
                shutil.copy2(str(f), str(xauth_dst))
                os.chmod(str(xauth_dst), 0o600)
                return ":0"  # Xwayland uses display :0
            except (OSError, PermissionError):
                pass
    return None


def find_existing_display() -> Tuple[Optional[str], Optional[int]]:
    """Look for a running X server. Returns (display_str, pid) or (None, None).

    Search order:
      1. $DISPLAY env var (current shell's display)
      2. /tmp/.X11-unix/X* socket files
      3. Handle mutter/Xwayland auth if needed
      4. Try to find via ps — look for Xorg / Xwayland processes
    """
    # 1. Check current session's DISPLAY
    disp = os.environ.get("DISPLAY")
    if disp:
        sock = Path(f"/tmp/.X11-unix/X{disp.lstrip(':')}")
        if sock.exists():
            pid = _find_x_server_pid(disp)
            return disp, pid

    # 2. Scan /tmp/.X11-unix/ for any X server sockets
    xdir = Path("/tmp/.X11-unix")
    if xdir.exists():
        for sock in sorted(xdir.iterdir()):
            num = sock.name.lstrip("X")
            try:
                display_num = int(num)
            except ValueError:
                continue
            disp_str = f":{display_num}"
            # Quick test: can we open it? (don't actually connect, just check existence)
            pid = _find_x_server_pid(disp_str)
            if pid is not None:
                return disp_str, pid

    # 3. Handle Xwayland auth — try to use mutter's cookie file
    xwayland_disp = _handle_xwayland_auth()
    if xwayland_disp:
        return xwayland_disp, 0

    # 4. Try to find via ps — look for Xorg / Xwayland processes
    try:
        result = subprocess.run(
            ["pgrep", "-f", "Xorg|Xwayland|xinit"],
            capture_output=True, text=True, timeout=2
        )
        if result.stdout.strip():
            # Found an X server process; guess its display
            for line in result.stdout.strip().splitlines():
                pid = int(line.strip())
                # Try to read /proc/<pid>/cmdline for display info
                try:
                    with open(f"/proc/{pid}/cmdline") as f:
                        cmdline = f.read()
                    if ":" in cmdline:
                        import re
                        m = re.search(r":(\d+)", cmdline)
                        if m:
                            return f":{m.group(1)}", pid
                except (OSError, ValueError):
                    continue
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return None, None


def _find_x_server_pid(display: str) -> Optional[int]:
    """Use xdpyinfo or X socket existence to confirm a display is alive."""
    try:
        result = subprocess.run(
            ["xdpyinfo", "-display", display],
            capture_output=True, timeout=1
        )
        if result.returncode == 0:
            # Found the PID by reading /tmp/.X11-unix/X<N> — map socket to PID via lsof/xprop
            num = display.lstrip(":")
            sock_path = Path(f"/tmp/.X11-unix/X{num}")
            try:
                result2 = subprocess.run(
                    ["lsof", str(sock_path)], capture_output=True, text=True, timeout=2
                )
                for line in result2.stdout.strip().splitlines()[1:]:  # skip header
                    parts = line.split()
                    if parts and parts[0] == "Xorg":  # typically the owner
                        return int(parts[1])
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
            # If we got xdpyinfo success but can't find PID, just say it exists
            return 0  # non-zero sentinel = display is alive, exact PID unknown
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return None


def probe_display(config: ServerConfig) -> Tuple[Optional[str], Optional[int]]:
    """Given config constraints, determine which display to use.

    Returns (display_str, pid). display_str is the X server we'll talk to.
    """
    # If user explicitly requested a display, try it first
    if config.display:
        disp = config.display
        sock = Path(f"/tmp/.X11-unix/X{disp.lstrip(':')}")
        if sock.exists():
            pid = _find_x_server_pid(disp)
            return disp, pid

    # Auto-detect existing display
    detected_disp, detected_pid = find_existing_display()

    if detected_disp:
        return detected_disp, detected_pid

    # No real display found — headless mode kicks in
    if config.headless or not detect_any_x_server():
        return None, None  # caller will spawn Xvfb

    raise DisplayNotFoundError(
        "No display server found and --headless was not specified. "
        "Start with --headless to auto-create a virtual framebuffer."
    )


def detect_any_x_server() -> bool:
    """Quick check whether any X server is reachable at all."""
    disp, _ = find_existing_display()
    return disp is not None
