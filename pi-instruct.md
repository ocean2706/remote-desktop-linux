# Task for Pi: Wire `molcajete6072` Web UI Rendering & `rdp_server.py` Bridge

## Context
- Test server: `wheel1@192.168.110.162` (passwordless SSH configured via `~/.ssh/fedora.key`).
- `rdp_server.py` (RDTP `RDT\x03`) is running on `192.168.110.162:3389`.
- `ws_gateway.py --molcajete` is running on `192.168.110.162:8080` (serving `/tmp/molcajete6072/molcajete6072-client/web` and proxying `/websocket-tunnel` to `127.0.0.1:4822`).
- `molcajete-daemon` is running on `127.0.0.1:4822` and already responds to `select,rdp;` with `args,...;`.

## Actions to Perform
1. **Update `molcajete6072-client/web/index.html` (and/or `molcajete-client.js`):**
   - After receiving `args`, send `size,<w>,<h>,96;` and `connect,<host>,<port>,...;` (matching the `args` list).
   - Add an HTML5 `<canvas>` to render incoming `img` / `rect` / `size` instructions and forward `mouse` / `key` / `clipboard` instructions back over the WebSocket.
2. **Wire `molcajete-daemon` (`molcajete6072-server`) to `rdp_server.py` (`127.0.0.1:3389`):**
   - On `connect`, open a TCP connection to `127.0.0.1:3389` (`RDT\x03`), complete `AUTH_RESPONSE` (`{"console": false}`), and translate `SCREEN_FRAME` (`0x05`) tiles into Guacamole `img` instructions + forward `mouse`/`key` instructions to `RDTP`.
3. **Deploy & Restart on `192.168.110.162`:**
   - Rebuild `molcajete-daemon` (`cargo build --release`) and restart it on `127.0.0.1:4822`.
   - Deploy updated `molcajete6072-client/web/` to `/tmp/molcajete6072/molcajete6072-client/web/`.

## Output Requirement
When finished, write a concise verification report to **`agy-response.md`** in this workspace listing:
- Files modified (local + `192.168.110.162`)
- Build/test commands run and their results
- What to check in `http://192.168.110.162:8080/`
