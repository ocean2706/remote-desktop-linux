"""Configuration for Linux RDP Server."""

import os
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class SessionConfig:
    """Describes one remote session."""
    name: str = "default"           # session label (like Windows session name)
    user: Optional[str] = None      # OS user owning the session
    display: Optional[str] = None   # X display to attach (:0, :1, etc.)
    is_console: bool = False        # True = connect to physical display (/console)
    headless: bool = False          # Auto-spawn Xvfb if no display exists
    session_id: int = 0             # Assigned at runtime (like Windows SID/session ID)
    pid: Optional[int] = None       # PID of the X server / Xvfb managing this session


@dataclass
class ServerConfig:
    """Global server configuration."""
    host: str = "0.0.0.0"
    port: int = 3389                # Match Windows RDP default

    auth_password: Optional[str] = None       # Plain password (dev only — use TLS + proper auth in prod)
    require_auth: bool = False

    headless: bool = False                  # Force Xvfb mode
    console_mode: bool = False              # /console flag → attach to physical display
    session_name: Optional[str] = None      # Named user session to attach to
    display: Optional[str] = None           # Override detected display (:0, :1…)

    xfb_width: int = 1920                   # Xvfb width when headless
    xfb_height: int = 1080
    xfb_depth: int = 16                     # Color depth for virtual framebuffer (16-bit default)

    capture_fps: float = 25.0               # Target screen update rate (max 25 fps)
    quality: int = 60                       # JPEG quality for compressed transport (0-100)
    enable_compression: bool = True         # Enable LZ4/zlib compression over the wire

    tls_cert: Optional[str] = None          # Path to TLS certificate PEM
    tls_key: Optional[str] = None           # Path to TLS private key PEM
    max_sessions_per_user: int = 3          # Max concurrent virtual sessions per user

    input_devices: list[str] = field(default_factory=list)  # /dev/input/eventN to read from (optional)


def parse_args():
    """Parse CLI arguments matching mstsc-like usage."""
    import argparse
    parser = argparse.ArgumentParser(
        description="Linux RDP Server — Windows session semantics",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Session behavior matches Windows Remote Desktop:

  --console            Like 'mstsc /console' — connect to the physical display
  --session NAME       Attach to existing named user session (no duplicate)
  --headless           Force Xvfb mode when no real display exists
  --display :N         Explicitly choose which X display to use

Examples:
  %(prog)s --console                 # take over what's on the monitor
  %(prog)s --session alice            # attach to Alice's existing desktop
  %(prog)s --headless                 # auto-spawn Xvfb, virtual sessions only
  %(prog)s --headless --session bob   # named headless session for Bob
""",
    )

    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=3389)
    parser.add_argument("--password", default=None, help="Plain-text auth password (dev mode)")
    parser.add_argument("--require-auth", action="store_true", default=False)

    # Session behavior flags — these drive the Windows-like semantics
    parser.add_argument("--console", action="store_true", default=False,
                        help="Console mode: connect to physical display (like mstsc /console)")
    parser.add_argument("--session", "--s", dest="session_name", default=None,
                        help="Attach to existing named user session")
    parser.add_argument("--headless", action="store_true", default=False,
                        help="Headless mode: auto-spawn Xvfb when no display exists")
    parser.add_argument("--display", "-d", default=None,
                        help="X display override (e.g. ':0')")

    # Tunables
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--depth", type=int, default=16)
    parser.add_argument("--fps", type=float, default=25.0)
    parser.add_argument("--quality", type=int, default=60)
    parser.add_argument("--no-compression", action="store_true", default=False)
    parser.add_argument("--tls-cert", default=None, help="TLS certificate PEM path")
    parser.add_argument("--tls-key", default=None, help="TLS private key PEM path")
    parser.add_argument("--max-sessions-per-user", type=int, default=3,
                        help="Max concurrent independent sessions per user (default: 3)")

    args = parser.parse_args()

    cfg = ServerConfig(
        host=args.host,
        port=args.port,
        auth_password=args.password,
        require_auth=args.require_auth,
        headless=args.headless,
        console_mode=args.console,
        session_name=args.session_name,
        display=args.display,
        xfb_width=args.width,
        xfb_height=args.height,
        xfb_depth=args.depth,
        capture_fps=args.fps,
        quality=args.quality,
        enable_compression=not args.no_compression,
        tls_cert=args.tls_cert,
        tls_key=args.tls_key,
        max_sessions_per_user=args.max_sessions_per_user,
    )

    # Derive session config from server flags
    cfg.session = SessionConfig(
        name=args.session_name or ("console" if args.console else "default"),
        user=None,  # filled in by session manager at runtime
        display=args.display,
        is_console=args.console,
        headless=args.headless,
    )

    return cfg
