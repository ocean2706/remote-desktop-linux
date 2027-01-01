#!/bin/bash
# Start RDP server in console mode with proper Xauthority for GNOME Wayland systems.

set -e

DISPLAY=${DISPLAY:-:0}
AUTH_COOKIE=$(ps aux | grep 'Xwayland :'"$DISPLAY"' ' | head -1 | awk '{for(i=1;i<=NF;i++) if($i=="-auth") print $(i+1)}')

if [ -z "$AUTH_COOKIE" ] || [ ! -f "$AUTH_COOKIE" ]; then
    echo "ERROR: Cannot find Xauthority cookie for display $DISPLAY"
    exit 1
fi

echo "Found auth cookie: $AUTH_COOKIE"
export DISPLAY="$DISPLAY"
export XAUTHORITY="$AUTH_COOKIE"

exec python3 -u rdp_server.py --display "$DISPLAY" --console "$@"
