# Remote Desktop Linux (RDTP)

An open-source, Linux-native remote desktop server, protocol (**RDTP** — Remote Desktop Terminal Protocol), and client ecosystem supporting **Wayland** (`gnome-shell --headless --virtual-monitor`), **X11/Xvfb** fallback, **Copy-on-Write (CoW) session isolation**, **Remmina plugin**, and a **WebSocket / Molcajete gateway**.

## Key Features

- **RDTP Wire Protocol (`v3`, port `4489`)**:
  - `10-byte` little-endian header + payload (`magic` + `version` + `type` + `payload_len`).
  - `64×64` dirty-tile diffing (`SCREEN_FRAME` `0x05`) with `zlib`/`lz4` compression (`0` bytes transmitted on idle frames).
  - Input forwarding (`0x06`–`0x09`), clipboard (`0x0E`/`0x0F`), keepalive (`0x0C`/`0x0D`), session listing (`0x15`), and expiring invite tokens (`0x10`/`0x11`).
- **Configurable Session Broker (`session_broker.py`)**:
  - `single` mode: 1 active interactive session per user (locks physical seat on remote attach).
  - `multi` mode: Up to `max_sessions_per_user` independent headless virtual sessions per user.
  - **CoW `$HOME` Overlay (`--cow-overlay`)**: Uses `overlayfs` (`lowerdir` = real `$HOME`, `upperdir` = per-session ephemeral dir) so single-profile apps (e.g., Firefox) run concurrently across sessions without profile lock collisions.
- **Security**:
  - Linux PAM authentication (`auth_pam.py`) with per-IP rate limiting (`rate_limiter.py`).
  - Optional TLS transport and expiring invite tokens (`invite_manager.py`).
- **WebSocket & Molcajete Gateway (`ws_gateway.py`, ports `8080` / `8443`)**:
  - `/ws-rdtp`: Binary Canvas mode (`<x:u16, y:u16, mime:u8> + bytes`) for GPU `createImageBitmap()` rendering.
  - `/ws-terminal`: Raw UTF-8 text streaming for SSH/TTY connections (bypasses video/tile pipelines).
  - `/websocket-tunnel`: Guacamole-compatible bounding-box merged JPEG/PNG instructions for Molcajete Web Client.
- **Clients & Cross-Platform Drafts**:
  - Native Python client (`rdp_client.py`)
  - Remmina plugin (`remmina-plugin-linuxrdp/`)
  - FreeBSD/Darwin server drafts (`freebsd-rdtp-server/`) and Windows gateway draft (`ms-win-rdtp/`)

## Quick Start

### 1. Install Dependencies
```bash
pip install -r requirements.txt
chmod +x rdp_server.py rdp_client.py
```

### 2. Run the RDTP Server
```bash
# Headless Wayland/X11 session (port 4489)
python3 rdp_server.py --headless

# Console mode (attach to physical display)
python3 rdp_server.py --console
```

### 3. Run the WebSocket Gateway (Optional)
```bash
python3 ws_gateway.py --port 8080
```

### 4. Connect with Native Client
```bash
python3 rdp_client.py --host <server-ip> --port 4489 [--session <name>] [--console]
```

## Verification & Tests

Run the protocol unit test suite:
```bash
python3 test_protocol.py
```

Latest verified results (`8 passed, 0 failed`):
- `[PASS]` Frame encode/decode round-trip (120 bytes)
- `[PASS]` Auth request/response (challenge-response)
- `[PASS]` Screen frame with 2 dirty rects
- `[PASS]` Input events (mouse move/click, key up/down)
- `[PASS]` Incomplete/truncated frame handling (returns `None`)
- `[PASS]` Ping/pong keepalive
- `[PASS]` Clipboard & auth credentials round-trip
- `[PASS]` Dirty-tile diff & patch
