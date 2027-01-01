#!/usr/bin/env python3
"""Server-side session management tool for Linux RDP Terminal Server.

Usage:
    ./session_ctl.py list
    ./session_ctl.py lock <loginctl-session-id>
    ./session_ctl.py unlock <loginctl-session-id>
    ./session_ctl.py invite <session-name> [--read-only] [--ttl 3600]
"""

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from invite_manager import InviteManager


def cmd_list():
    res = subprocess.run(["loginctl", "list-sessions", "--no-legend"], capture_output=True, text=True)
    print("ID\tUID\tUSER\tSEAT\tTTY")
    for line in res.stdout.strip().splitlines():
        print(line)


def cmd_lock(session_id: str, unlock: bool = False):
    action = "unlock-session" if unlock else "lock-session"
    res = subprocess.run(["loginctl", action, session_id], capture_output=True, text=True)
    if res.returncode != 0:
        print(f"Error: {res.stderr.strip()}", file=sys.stderr)
        sys.exit(res.returncode)
    print(f"Session {session_id}: {action} OK")


def cmd_invite(session_name: str, read_only: bool, ttl: int):
    mgr = InviteManager()
    rec = mgr.create_invite(session_name=session_name, created_by="cli", read_only=read_only, ttl_seconds=ttl)
    print(f"Invite token: {rec.token} (session={rec.session_name}, read_only={rec.read_only}, ttl={ttl}s)")


def main():
    p = argparse.ArgumentParser(description="Linux RDP Session Management Tool")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List active OS/desktop sessions")

    p_lock = sub.add_parser("lock", help="Lock a session")
    p_lock.add_argument("session_id")

    p_unlock = sub.add_parser("unlock", help="Unlock a session")
    p_unlock.add_argument("session_id")

    p_inv = sub.add_parser("invite", help="Generate a unique session invite token")
    p_inv.add_argument("session_name")
    p_inv.add_argument("--read-only", action="store_true", default=False)
    p_inv.add_argument("--ttl", type=int, default=3600)

    args = p.parse_args()
    if args.cmd == "list":
        cmd_list()
    elif args.cmd == "lock":
        cmd_lock(args.session_id, unlock=False)
    elif args.cmd == "unlock":
        cmd_lock(args.session_id, unlock=True)
    elif args.cmd == "invite":
        cmd_invite(args.session_name, args.read_only, args.ttl)


if __name__ == "__main__":
    main()
