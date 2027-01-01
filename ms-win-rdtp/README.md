# Windows RDTP Server & Protocol Translator (`ms-win-rdtp`)

Draft Windows server for **RDTP** (`RDT\x03`) with two modes:

1. **Direct Console Mode (Single-Session):**
   - Captures the active Windows desktop via `mss` / DXGI Desktop Duplication.
   - Injects mouse/keyboard via `user32.dll` `SendInput`.
   - Authenticates users via `advapi32.dll` `LogonUserW`.

2. **RDTP → MS-RDP Gateway / Translator Mode (`--rdp-gateway`):**
   - Accepts `RDTP` (`RDT\x03`) connections on port `3391` (or `3389` when RDS is on another port/host).
   - Translates `RDTP` frames into an upstream MS-RDP / RD Gateway session (e.g. via `libfreerdp` / `xfreerdp` / `wfreerdp` headless client bridge), enabling **multi-session Windows Server RDS** without replacing Windows' kernel session manager.

## Dependencies (Windows)
```powershell
pip install mss pillow
```

## Run (Draft)
```powershell
# Direct console mode
python win_rdtp_server.py --port 3389

# Gateway / protocol translation mode
python win_rdtp_server.py --port 3391 --rdp-gateway 127.0.0.1:3389
```
