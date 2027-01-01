# Quick Start: Remote Desktop Service on Debian 13 + GNOME

## Prerequisites
- Target host: `192.168.110.162` (Debian 13 trixie with GNOME)
- SSH access: `wheel1@192.168.110.162` (password: toor!@, sudo required)

## Option A: Automated Installation (Recommended)

```bash
# Copy the install script to the target and run it
scp install.sh wheel1@192.168.110.162:/tmp/
ssh wheel1@192.168.110.162 "bash /tmp/install.sh"
```

This will:
- Install system packages (xvfb, weston, pipewire, gstreamer)
- Install Python dependencies (python-xlib, lz4, cryptography)
- Configure GDM3 for headless operation with auto-login
- Create and enable the `rdp-service@wheel1` systemd service

## Option B: Manual Installation

### Step 1: Install System Dependencies
```bash
sudo apt-get update
sudo apt-get install -y xvfb weston python3-pip libx11-dev libxi-dev libxtst-dev pipewire gstreamer1.0-tools
```

### Step 2: Install Python Dependencies
```bash
pip3 install --user python-xlib asyncio-websocket lz4 cryptography
```

### Step 3: Configure GDM3 for Headless Mode
Edit `/etc/gdm3/custom.conf`:
```ini
[daemon]
AutomaticLoginEnable = true
AutomaticLogin = wheel1
TimedLoginEnable = true
TimedLoginDelay = 2

[security]
DisallowTCP = false
```

### Step 4: Start the Service
```bash
sudo systemctl daemon-reload
sudo systemctl enable rdp-service@wheel1.service
sudo systemctl start rdp-service@wheel1.service
journalctl -u rdp-service@wheel1 -f  # Watch logs
```

## Verify Installation

```bash
# Check service status
systemctl status rdp-service@wheel1

# Verify listening ports
ss -tlnp | grep -E '3389|3390'

# Test local connection (if running on same host)
./rdp_client.py --host localhost --port 3389
```

## Connect to the Service

### Using Native TCP Client
```bash
python3 rdp_client.py --host 192.168.110.162 --port 3389
```

### Using WebSocket (for browser-based clients)
```bash
# The server exposes wss:// on port 3390 by default
# Use a WebSocket client or integrate with Remmina plugin
```

### Using Console Mode (attach to existing GNOME session)
```bash
python3 rdp_service.py --user wheel1 --console --display :0
```

## Troubleshooting

### "Permission denied" when connecting
- Ensure the service is running: `systemctl status rdp-service@wheel1`
- Check firewall rules: `sudo ufw status` or `sudo iptables -L`

### Black screen or no display
- Verify X server is accessible: `xdpyinfo -display :0`
- For Wayland sessions, ensure PipeWire is running: `systemctl --user status pipewire`

### Input not working
- Check XTest extension availability: `xdpyinfo | grep XTEST`
- For Wayland input, verify portal permissions in GNOME settings

## Service Management

```bash
# Stop the service
sudo systemctl stop rdp-service@wheel1

# Restart after configuration changes
sudo systemctl restart rdp-service@wheel1

# View logs
journalctl -u rdp-service@wheel1 -f --since "10 minutes ago"

# Disable auto-start
sudo systemctl disable rdp-service@wheel1.service
```

## Architecture Notes

- **Default port**: 3389 (TCP), 3390 (WebSocket)
- **Session mode**: Attaches to existing GNOME session (:0) by default
- **Headless mode**: Spawns Xvfb on :9 if no display is active
- **Encryption**: All traffic encrypted with X25519 + XSalsa20-Poly1305
- **Compression**: LZ4 for static regions, H.264/VP8 for video (if available)

## Next Steps

1. Test the connection from a remote machine
2. Configure firewall rules to allow only trusted IPs
3. Set up SSH key authentication for the wheel1 user (replace password auth)
4. Consider adding multi-user support with session isolation
