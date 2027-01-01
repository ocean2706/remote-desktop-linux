# Linux Remote Desktop Server — Windows RDP Behavior Clone

A remote desktop server for Linux that mimics **Windows Remote Desktop (mstsc.exe)** session semantics:
- Connects to existing user sessions (doesn't spawn duplicates by default)
- `/console` mode connects directly to the physical display session
- Works headless (auto-spawns Xvfb when no display exists)
- Attaches to active sessions like Windows does

## Architecture

```
┌──────────────┐    TCP/streaming    ┌─────────────────────────────────────┐
│  Client      │◄──────────────────►│  Server Daemon (port 3389)          │
│  (any OS)    │                    │                                     │
└──────────────┘                    │  Session Manager                     │
                                    │   ├── Detect/display server         │
                                    │   ├── Console mode (physical tty)   │
                                    │   ├── Attach to existing session   │
                                    │   └── Xvfb fallback (headless)     │
                                    │                                     │
                                    │  Screen Capture (XShm, fast)        │
                                    │  Input Forwarder (XTest / uinput)  │
                                    │  Protocol Encoder/Decoder          │
                                    └────────────────┬────────────────────┘
                                                     │ X11 protocol
                                              ┌──────┴───────┐
                                              │ Display      │
                                              │ (X/Wayland)   │
                                              │ or Xvfb       │
                                              └──────────────┘
```

## Session Behavior Compared to Windows RDP

| Scenario | Windows RDP (`mstsc`) | This Server |
|----------|----------------------|-------------|
| Connect to idle session (no `/console`) | Spawns new session or reuses existing virtual one | Spawns Xvfb-based virtual session or attaches to idle user X session |
| Connect with `/console` | Attaches to console session #0, kicks local if active | Connects directly to physical display/tty7 output |
| Connect to active remote session without `/console` | Disconnects the remote user's session | Same: takes over the existing session (Windows behavior) |
| Headless server | N/A — Windows always has a "session 0" | Auto-spawns Xvfb; acts as the display |
| Multiple monitors | Supports via RDP multi-monitor | Supports via Xinerama/Xrandr mirroring |

## Modes of Operation

### Mode 1: With Display Server (normal desktop)
```bash
# Attach to existing user session on display :0
./rdp_server --display :0 --attach-session alice

# Console mode — connect to what's on the physical monitor
./rdp_server --console --display :0
```

### Mode 2: Headless (no display server)
```bash
# Auto-spawns Xvfb, serves virtual sessions
./rdp_server --headless
./rdp_server --headless --session alice   # named session for user alice
```

### Mode 3: Console mode on a running desktop
```bash
# Like mstsc.exe /console — take over the physical display
./rdp_server --console

# Specific display
./rdp_server --console --display :0
```

## Client Usage

```bash
# Connect to server (standard protocol, port 3389)
./rdp_client.py --host <server-ip> [--session alice] [--console] [--password P@ssw0rd]

# Example: attach to Alice's session on the headless box
./rdp_client.py --host 192.168.1.50 --session alice

# Example: console mode — take over physical display
./rdp_client.py --host 192.168.1.50 --console
```

## Requirements

- Python 3.8+
- Xvfb (for headless mode): `sudo apt install xvfb`
- xdotool (optional, for input simulation): `sudo apt install xdotool`
- python-xlib: `pip install python-xlib`
- Pillow: `pip install pillow`

## Installation

```bash
cd remote-desktop-linux
pip install -r requirements.txt
chmod +x rdp_server.py rdp_client.py
```

## Security Notes

This is a development-grade implementation. For production use:
- Add TLS (replace the plain TCP layer)
- Implement proper authentication beyond password
- Add rate limiting and connection throttling
- Consider SSH tunneling for transport
