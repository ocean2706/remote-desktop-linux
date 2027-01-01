"""Session manager — implements Windows RDP session semantics on Linux.

Windows RDP behavior we're replicating:
  - /console → attach directly to the physical console session (no duplication)
  - Named session → find and attach to existing user session; don't create a new one
  - Unnamed/idle → may spawn a virtual session if none exists, or reuse idle one

This is fundamentally different from Linux VNC solutions which typically:
  - Create their own X server/session for every connection (x11vnc can share but doesn't by default)
  - Have no concept of "attaching" to an existing user's desktop
"""

import os
import signal
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Optional, Dict, Callable

from config import ServerConfig, SessionConfig
from display_handler import XvfbManager, probe_display, detect_any_x_server


@dataclass
class ActiveSession:
    """Represents a running remote session."""
    name: str
    user: Optional[str]
    display: str                    # X display we're serving from (:0, :99, etc.)
    pid: int                        # PID of the X server / Xvfb managing this
    is_console: bool                # True if attached to physical display
    client_count: int = 0           # Number of connected clients (console sessions are exclusive)


class SessionManager:
    """Manages remote desktop sessions with Windows RDP semantics.

    Responsibilities:
      - Resolve which X display to use based on config flags
      - Spawn/attach/manage Xvfb for virtual sessions
      - Track active sessions and enforce console exclusivity
      - Provide the "active" display string for the capture/input pipeline
    """

    def __init__(self, config: ServerConfig):
        self.config = config
        self._xvfb_mgr: Optional[XvfbManager] = None
        self._sessions: Dict[str, ActiveSession] = {}
        self._lock = threading.Lock()
        self._next_session_id = 1

    @property
    def xvfb(self) -> Optional[XvfbManager]:
        return self._xvfb_mgr

    def initialize(self) -> str:
        """Resolve display and prepare the session. Returns the X display to use."""
        cfg = self.config.session

        # --- Console mode: attach to physical display, no virtual session ---
        if cfg.is_console:
            return self._init_console_mode()

        # --- Named session: find or create ---
        if cfg.name and cfg.name != "default":
            existing = self._find_existing_session(cfg.name)
            if existing:
                # Reuse the already-running session (Windows behavior!)
                print(f"[session] Reusing existing session '{cfg.name}' on {existing.display}")
                return existing.display

        # --- No real display + not console → spawn Xvfb ---
        needs_xvfb = self.config.headless or not detect_any_x_server()
        if cfg.display is None:  # no explicit override
            # In headless mode, skip detection and force Xvfb spawn
            if self.config.headless:
                pass  # fall through to _spawn_virtual_session below
            else:
                detected, _ = probe_display(self.config)
                if detected:
                    return detected

        # Spawn Xvfb for this session
        return self._spawn_virtual_session(cfg)

    def _init_console_mode(self) -> str:
        """Console mode — attach to the physical display. Like mstsc /console.

        On Linux, the "physical" display is whatever's currently showing on
        the monitor — typically X on :0 or Wayland on tty7.
        """
        print("[session] Console mode: attaching to physical display")
        disp, _ = probe_display(self.config)
        if not disp:
            # If no real display exists and we're in console mode...
            # This is a contradiction — console implies there IS a physical display.
            # But handle gracefully by falling back to Xvfb (single user).
            print("[session] WARNING: No physical display found; spawning Xvfb as fallback")
            return self._spawn_virtual_session(self.config.session)

        session = ActiveSession(
            name="console",
            user=os.environ.get("USER"),
            display=disp,
            pid=_get_x_server_pid(disp),
            is_console=True,
        )
        with self._lock:
            self._sessions["console"] = session

        return disp

    def _find_existing_session(self, name: str) -> Optional[ActiveSession]:
        """Look for an existing session by name (check Xvfb locks / known processes)."""
        # Check if a session with this name is already running
        with self._lock:
            if name in self._sessions and self._sessions[name].pid:
                pid = self._sessions[name].pid
                # Verify process still alive
                try:
                    os.kill(pid, 0)
                    return self._sessions[name]
                except ProcessLookupError:
                    pass

        # Check for Xvfb processes that might be an orphaned session
        try:
            result = subprocess.run(
                ["pgrep", "-f", f"Xvfb.*:{name}"],  # heuristic — not perfect
                capture_output=True, text=True, timeout=1
            )
            if result.stdout.strip():
                pid = int(result.stdout.strip().splitlines()[0])
                print(f"[session] Found orphaned session '{name}' with PID {pid}")
                return ActiveSession(
                    name=name, user=None, display=f":{self._guess_display_num(pid)}",
                    pid=pid, is_console=False,
                )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass

        return None

    def _spawn_virtual_session(self, cfg: SessionConfig) -> str:
        """Create a new Xvfb-backed virtual session."""
        print(f"[session] Spawning virtual session '{cfg.name}' "
              f"({self.config.xfb_width}x{self.config.xfb_height}x{self.config.xfb_depth})")

        self._xvfb_mgr = XvfbManager(
            width=self.config.xfb_width,
            height=self.config.xfb_height,
            depth=self.config.xfb_depth,
        )
        display = self._xvfb_mgr.start()

        session = ActiveSession(
            name=cfg.name or "default",
            user=os.environ.get("USER"),
            display=display,
            pid=self._xvfb_mgr.pid,
            is_console=False,
        )

        with self._lock:
            self._sessions[session.name] = session

        return display

    def get_active_session(self) -> Optional[ActiveSession]:
        """Return the currently active session."""
        with self._lock:
            if "console" in self._sessions and self._sessions["console"].is_console:
                return self._sessions["console"]
            # Return most recently added non-console session
            for name, s in reversed(self._sessions.items()):
                if not s.is_console:
                    return s
        return None

    def shutdown(self):
        """Clean up all sessions and stop Xvfb."""
        print("[session] Shutting down all sessions")
        if self._xvfb_mgr:
            self._xvfb_mgr.stop()
        with self._lock:
            for name, sess in self._sessions.items():
                if sess.pid:
                    try:
                        os.kill(sess.pid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
            self._sessions.clear()

    def _guess_display_num(self, pid: int) -> int:
        """Heuristic: guess display number from Xvfb PID."""
        # Try reading /proc/<pid>/cmdline for the display argument
        try:
            with open(f"/proc/{pid}/cmdline") as f:
                cmdline = f.read()
            import re
            m = re.search(r":(\d+)", cmdline)
            if m:
                return int(m.group(1))
        except (OSError, ValueError):
            pass
        # Fallback to a unique number in 90-99 range
        for n in range(90, 100):
            import pathlib
            if not pathlib.Path(f"/tmp/.X{n}-lock").exists():
                return n
        return 99


def _get_x_server_pid(display: str) -> int:
    """Try to find the PID of an X server on a given display."""
    try:
        result = subprocess.run(
            ["xdotool", "search", "--class", "Xorg"],
            capture_output=True, text=True, timeout=1
        )
        if result.stdout.strip():
            return int(result.stdout.splitlines()[0])
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    # Fallback: parse /tmp/.X11-unix/X<N> owner via ls -la
    num = display.lstrip(":")
    sock_path = f"/tmp/.X11-unix/X{num}"
    try:
        result = subprocess.run(
            ["stat", "-c", "%Y", sock_path],
            capture_output=True, text=True, timeout=1
        )
        # Can't get PID from stat alone; return 0 as sentinel
        return 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    return 0
