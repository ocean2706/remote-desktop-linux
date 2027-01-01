#!/bin/bash
# Installation script for remote-desktop-linux on Debian 13 + GNOME
# Target: wheel1@192.168.168.110.162 with sudo access

set -e

echo "=== Remote Desktop Service Installation ==="
echo ""

# Step 1: Install system packages
echo "[1/4] Installing system dependencies..."
sudo apt-get update -qq
sudo apt-get install -y -qq \
    xvfb \
    weston \
    python3-pip \
    libx11-dev \
    libxi-dev \
    libxtst-dev \
    libxdamage-dev \
    libxext6 \
    pipewire \
    gstreamer1.0-tools

# Step 2: Install Python dependencies
echo "[2/4] Installing Python packages..."
pip3 install --user python-xlib asyncio-websocket lz4 cryptography

# Step 3: Configure GDM3 for headless operation
echo "[3/4] Configuring GDM3 for headless mode..."
cat > /tmp/gdm-custom.conf << 'EOF'
[daemon]
AutomaticLoginEnable = true
AutomaticLogin = wheel1
TimedLoginEnable = true
TimedLoginDelay = 2

[security]
DisallowTCP = false

[xdmcp]
Enable = false

[greeter]
# Allow remote connections without physical display
EOF

sudo cp /tmp/gdm-custom.conf /etc/gdm3/custom.conf
rm -f /tmp/gdm-custom.conf

# Step 4: Create systemd service for the remote desktop server
echo "[4/4] Creating systemd service..."
cat > /tmp/rdp-service@.service << 'EOF'
[Unit]
Description=Remote Desktop Service for %i
After=display-manager.service network-online.target
Wants=network-online.target

[Service]
Type=simple
User=%i
Group=%i
ExecStart=/usr/bin/python3 /opt/remote-desktop-linux/rdp_service.py --user %i
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

# Environment for Wayland compatibility
Environment=XDG_SESSION_TYPE=wayland
Environment=PULSE_SERVER=unix:/run/user/%i/pipeWire-0

[Install]
WantedBy=graphical.target
EOF

sudo cp /tmp/rdp-service@.service /etc/systemd/system/rdp-service@.service
rm -f /tmp/rdp-service@.service

# Reload systemd and enable service
sudo systemctl daemon-reload
sudo systemctl enable rdp-service@wheel1.service

echo ""
echo "=== Installation Complete ==="
echo ""
echo "Next steps:"
echo "  1. Reboot or restart GDM: sudo systemctl restart gdm3"
echo "  2. Start the service: sudo systemctl start rdp-service@wheel1"
echo "  3. Check status: journalctl -u rdp-service@wheel1 -f"
echo ""
echo "Connect with:"
echo "  Native client: ./rdp_client.py --host 192.168.110.162 --port 3389"
echo "  WebSocket:     wss://192.168.110.162:3390/rdp"
echo ""
