#!/bin/bash
# Pre-deployment verification script
# Run this on the target host to check for conflicts before installation

echo "=== Remote Desktop Service - Deployment Verification ==="
echo ""

# Check OS
echo "[INFO] Operating System:"
cat /etc/os-release | grep PRETTY_NAME
echo ""

# Check display manager
echo "[CHECK] Display Manager Status:"
if systemctl is-active gdm3.service &>/dev/null; then
    echo "  ✅ GDM3 is active"
else
    echo "  ⚠️  GDM3 is not active"
fi

if [ -f /etc/X11/default-display-manager ]; then
    DM=$(cat /etc/X11/default-display-manager)
    echo "  Default display manager: $DM"
fi
echo ""

# Check for conflicting services
echo "[CHECK] Conflicting Services:"
for svc in vncserver x11vnc Xvfb weston; do
    if pgrep -x "$svc" &>/dev/null; then
        echo "  ❌ CONFLICT: $svc is running!"
    else
        echo "  ✅ No conflict: $svc not running"
    fi
done
echo ""

# Check X display sockets
echo "[INFO] Active X Display Sockets:"
ls -1 /tmp/.X11-unix/ 2>/dev/null | while read sock; do
    echo "  - $sock"
done
if [ -z "$(ls /tmp/.X11-unix/ 2>/dev/null)" ]; then
    echo "  (none)"
fi
echo ""

# Check available resources
echo "[INFO] System Resources:"
free -h | grep Mem | awk '{print "  Memory: Total=" $2 " Used=" $3 " Free=" $4}'
df -h / | tail -1 | awk '{print "  Disk:   Total=" $2 " Used=" $3 " Available=" $4}'
echo ""

# Check Python and dependencies
echo "[CHECK] Python Environment:"
if command -v python3 &>/dev/null; then
    echo "  ✅ Python $(python3 --version)"
    
    # Check key packages
    for pkg in xlib lz4 cryptography websockets; do
        if python3 -c "import $pkg" 2>/dev/null; then
            echo "  ✅ Package: $pkg"
        else
            echo "  ❌ Missing: $pkg (will be installed)"
        fi
    done
else
    echo "  ❌ Python 3 not found"
fi
echo ""

# Check sudo access
echo "[CHECK] Sudo Access:"
if sudo -n true 2>/dev/null; then
    echo "  ✅ Passwordless sudo available"
elif [ -f ~/.sudo_as_admin_successful ]; then
    echo "  ⚠️  Sudo requires password (will be prompted during install)"
else
    echo "  ❌ No sudo access detected"
fi
echo ""

# Check GDM3 configuration
echo "[INFO] GDM3 Configuration:"
if [ -f /etc/gdm3/custom.conf ]; then
    # Show non-commented lines
    grep -v '^#' /etc/gdm3/custom.conf 2>/dev/null | grep -v '^$' || echo "  (all defaults)"
else
    echo "  ⚠️  /etc/gdm3/custom.conf does not exist"
fi
echo ""

# Check for existing service
echo "[CHECK] Existing Service:"
if systemctl list-unit-files | grep -q rdp-service; then
    echo "  ⚠️  rdp-service already installed (will be updated)"
else
    echo "  ✅ No existing rdp-service"
fi
echo ""

# Summary
echo "=== Verification Complete ==="
echo ""
echo "If all checks pass, proceed with:"
echo "  bash install.sh"
echo ""
echo "Or run manually for each step as documented in QUICKSTART.md"
