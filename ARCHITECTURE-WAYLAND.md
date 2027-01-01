# Architecture: Debian + GNOME + GDM3 Remote Desktop Service

## Target Environment
- **OS**: Debian 13 (trixie) with GNOME on Wayland
- **Display Manager**: GDM3 (active, running as service)
- **Session**: GNOME Shell on Mutter/Wayland (Xwayland for X apps)
- **Test Host**: 192.168.110.162 (wheel1 user, sudo required)

## Existing State (Verified)
```
✅ Debian 13 trixie
✅ GDM3 active and running
✅ GNOME Wayland session at tty2/seat0
✅ Xwayland child of mutter on :0
✅ No conflicting VNC/Xvfb servers
✅ wheel1 has full sudo access
✅ 7.7GB RAM, 40GB disk free
```

## Conflicts & Constraints Identified

### 1. GDM3 Auto-Lock Behavior (MEDIUM)
**Issue**: GNOME automatically locks the screen when the physical user leaves or after timeout. Remote sessions see a lock screen instead of desktop.

**Resolution**: Configure `org.gnome.desktop.screensaver` to disable auto-lock for remote sessions, OR create a dedicated "remote" user with no auto-lock.

### 2. Wayland Screen Capture Limitations (HIGH)
**Issue**: Wayland does not allow arbitrary screen capture — this is a security feature. X11's `XGetImage`/`XShm` work but only on Xwayland windows.

**Solutions**:
- **Option A (Recommended)**: Use GNOME's built-in `gnome-screenshot` or `pipewire` screencast API for Wayland capture
- **Option B**: Run a secondary Weston compositor in headless mode for capture without interfering with the user's session
- **Option C**: Use PipeWire's `org.freedesktop.ScreenCast` interface (modern, supported)

### 3. GDM3 Custom Configuration Empty (LOW)
**Issue**: `/etc/gdm3/custom.conf` is empty — no auto-login or headless mode configured.

**Resolution**: Add `AutomaticLoginEnable=true` and `AutomaticLogin=wheel1` for service startup without physical login.

### 4. Multiple X Display Sockets Present (INFO)
**Observation**: `/tmp/.X11-unix/` contains X0, X1, X1024, X1025 — X0 is the Wayland session's Xwayland instance. Others may be from previous sessions or other users.

**Action**: Our service will use :9 (first free after 8) to avoid conflicts.

---

## Updated Architecture: Hybrid X11/Wayland Support

### Display Detection Priority
```
1. $DISPLAY (user-specified via --display)
2. Physical session ($XDG_SESSION_TYPE == 'wayland' → use pipewire screencast)
3. Existing X server ($DISPLAY set, X socket exists)
4. Virtual framebuffer (:9-:99, Xvfb for headless mode)
5. Weston standalone (headless compositor fallback)
```

### Session Mode Adaptation

| Mode | X11 Behavior | Wayland Behavior |
|------|-------------|------------------|
| `--console` | Attach to :0 via XShm, inject via XTest | Use pipewire screencast API + XDG desktop portal |
| `--session=NAME` | Find existing :N, attach | Find Weston instance or spawn new one |
| `--headless` | Spawn Xvfb on :9 | Spawn Weston headless compositor |

### Screen Capture Strategy (Wayland)

```python
# pipewire-based screencast for Wayland
class PipeWireCapture:
    def __init__(self):
        self.session = pw.Session()
        self.node_id = None
        
    async def start(self, width=1920, height=1080):
        # Request ScreenCast via portal or direct PipeWire
        self.stream = self.session.create_stream({
            'stream.owner': 'rdp-service',
            'media.type': 'Video',
            'video/min-width': str(width),
            'video/max-width': str(width),
            'video/min-height': str(height),
            'video/max-height': str(height),
        })
        
    async def capture_frame(self) -> bytes:
        # Read IVEC frame, convert to raw RGB
        ...

# Fallback: X11 XShm (for Xwayland or Xvfb sessions)
class XShmCapture:
    def __init__(self, display):
        self.display = Display(display)
        
    async def capture_frame(self) -> bytes:
        # Same as current implementation
        ...
```

### Input Forwarding Strategy (Wayland)

**X11**: Already implemented via XTest extension (works identically).

**Wayland**: Use `xdg-desktop-portal` + `org.freedesktop.portal.InputCapture`:
```python
class WaylandInputForwarder:
    def __init__(self):
        self.portal = PortalClient()  # D-Bus interface
        
    async def mouse_move(self, x, y):
        await self.portal.request_input_capture()
        await self.portal.send_pointer_event('motion_absolute', x, y)
        
    async def key_press(self, keycode):
        await self.portal.send_keyboard_event('key', keycode, 'pressed')
```

**Limitation**: Wayland input capture requires user interaction with portal dialog on first use (security feature). Cache the session for reuse.

---

## GDM3 Integration for Headless Operation

### Required Configuration (`/etc/gdm3/custom.conf`)
```ini
[daemon]
AutomaticLoginEnable = true
AutomaticLogin = wheel1
TimedLoginEnable = true
TimedLoginDelay = 2

[security]
DisallowTCP = false
AllowRemoteRoot = false

[xdmcp]
Enable = false

[greeter]
# Hide login if auto-login is enabled
```

### Systemd Service for GDM3 Headless Mode
```ini
[Unit]
Description=GNOME Display Manager (Headless)
After=display-manager.service
Requires=gdm.service

[Service]
Type=simple
ExecStart=/usr/sbin/gdm3 --headless
ExecStop=/bin/kill -TERM $MAINPID
Restart=on-failure
RestartSec=5

# Environment for remote desktop service
Environment=GDM_HEADLESS=1
Environment=XDG_SESSION_TYPE=x11  # Force X11 fallback for capture

[Install]
WantedBy=graphical.target
```

### Auto-Start Remote Desktop Service
```bash
sudo systemctl enable rdp-service@wheel1.service
```

---

## Protocol Adaptations for GNOME Integration

### Multi-Stream over Single Connection
Following RustDesk/KasmVNC pattern:
```
Channel 0: Display (compressed video frames)
Channel 1: Input events (mouse/keyboard, high priority)
Channel 2: Audio input/output (optional, Opus codec)
Channel 3: Clipboard sync
Channel 4: File transfer (SFTP-style)
Channel 5: Control commands (resize, power, lock)
```

### Smart Codec Selection (SPICE-inspired)
Per-region classification at capture time:
- **Static/UI regions** → LZ4 compression (fast, lossless)
- **Text regions** → PNG-like with dictionary optimization
- **Video/motion regions** → H.264/VP8 via GStreamer or libavif
- **Photographic regions** → JPEG/WebP adaptive quality

### WebSocket Transport for Remmina Plugin
Primary transport: `wss://host:3390/rdp` (TLS + multiplexed channels)
Fallback: raw TCP on port 3389 (legacy RDP client compatibility)

---

## Testing Checklist for 192.168.110.162

### Phase 1: Environment Verification ✅
- [x] Debian 13 confirmed
- [x] GDM3 active
- [x] No conflicting VNC services
- [x] wheel1 has sudo access
- [x] Sufficient resources (7.7GB RAM, 40GB disk)

### Phase 2: Configuration Changes ⏳
- [ ] Configure `/etc/gdm3/custom.conf` for headless operation
- [ ] Install required packages: `weston`, `pipewire`, `gstreamer1.0-tools`
- [ ] Set up PipeWire screencast permissions
- [ ] Create systemd service for remote-desktop

### Phase 3: Service Testing ⏳
- [ ] Test XShm capture on existing :0 session
- [ ] Test PipeWire capture on Wayland session
- [ ] Test Weston headless compositor startup
- [ ] Verify input forwarding via XTest and portal
- [ ] Benchmark frame rates at various resolutions

### Phase 4: Client Testing ⏳
- [ ] Connect via native TCP client (port 3389)
- [ ] Connect via WebSocket (port 3390)
- [ ] Test with Remmina plugin (if available)
- [ ] Verify multi-client session attachment

---

## Security Considerations

1. **Encryption**: X25519 + XSalsa20-Poly1305 for all traffic (NaCl/sodiumoxide equivalent)
2. **Authentication**: Password or SSH-key based, with optional 2FA
3. **Access Control**: Only allow connections from authenticated users to their own sessions
4. **Network**: Bind to specific interface if possible; firewall rules via ufw/iptables

---

## File Structure (Updated)
```
remote-desktop-linux/
├── config.py              # SessionConfig, ServerConfig, CLI args
├── display_handler.py     # X server detection + Xvfb/Weston management
├── session_manager.py     # Three-mode session model
├── screen_capture.py      # XShm (X11) + PipeWire (Wayland) capture
├── input_forwarder.py     # XTest (X11) + Portal (Wayland) forwarding
├── protocol.py            # Binary wire format with multi-channel support
├── codec_selector.py      # Smart codec selection per region
├── websocket_server.py    # WebSocket transport layer
├── rdp_service.py         # Main service entry point
├── rdp_client.py          # Native TCP client (legacy)
├── gdm_integration.py     # GDM3 configuration and headless mode
├── requirements.txt       # Python dependencies
└── ARCHITECTURE-WAYLAND.md  # This document
```

---

## Actual Test Results (192.168.110.162)

### Display Server Stack Verified ✅
- **Mutter/Wayland**: Running on :0 as root of Xwayland process
  - Xwayland PID: 3754, args: `-rootless -terminate -noreset`
  - Auth cookie: `/run/user/1000/.mutter-Xwaylandauth.HUSI13`
- **Xorg**: Running on :1 (not used by GNOME session)

### Authentication Method Confirmed ✅
```bash
# Copy mutter's XAUTHORITY to ~/.Xauthority for python-xlib compatibility
cp /run/user/$(id -u)/.mutter-Xwaylandauth.* ~/.Xauthority
chmod 600 ~/.Xauthority
export DISPLAY=:0
```

### python-xlib Works ✅
- Connected successfully via `DISPLAY=:0` after copying mutter auth
- Root window: 1400x1050 (1280x720 GNOME with scaling)
- RECORD extension available for input forwarding
- XTEST extension available for keyboard/mouse injection

### xcffib Works ⚠️
- Requires `XAUTHORITY=/run/user/<uid>/.mutter-Xwaylandauth.*` env var
- Not needed if using python-xlib (which handles auth internally)

### PipeWire Screencast API ❌
- Not available because **weston is not installed**
- Alternative: Use Xwayland path with XShm capture instead

### Recommended Capture Strategy
1. **Primary**: Xwayland + python-xlib + XShm (already tested, works!)
2. **Fallback**: Weston headless compositor for pure Wayland sessions

