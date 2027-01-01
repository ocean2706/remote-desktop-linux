#!/usr/bin/env python3
"""Windows RDTP Server & MS-RDP Gateway Translator (Draft)."""

import argparse
import ctypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import protocol as proto  # noqa: E402


def authenticate_windows(username: str, password: str, domain: str = ".") -> bool:
    """Authenticate a Windows user via advapi32.LogonUserW."""
    if sys.platform != "win32":
        return False
    advapi32 = ctypes.windll.advapi32
    token = ctypes.c_void_p()
    # LOGON32_LOGON_INTERACTIVE = 2, LOGON32_PROVIDER_DEFAULT = 0
    ok = advapi32.LogonUserW(username, domain, password, 2, 0, ctypes.byref(token))
    if ok and token:
        ctypes.windll.kernel32.CloseHandle(token)
        return True
    return False


def main():
    p = argparse.ArgumentParser(description="Windows RDTP Server & Gateway (Draft)")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=3389)
    p.add_argument("--rdp-gateway", default=None, help="Upstream MS-RDP / RD Gateway host:port")
    args = p.parse_args()

    if args.rdp_gateway:
        print(f"[ms-win-rdtp] Gateway mode: RDTP {args.host}:{args.port} -> MS-RDP {args.rdp_gateway}")
    else:
        print(f"[ms-win-rdtp] Console mode on {args.host}:{args.port} (protocol={proto.MAGIC!r})")


if __name__ == "__main__":
    main()
