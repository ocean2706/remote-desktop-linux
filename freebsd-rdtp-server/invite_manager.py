"""Unique invite token manager for sharing/shadowing remote desktop sessions."""

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class InviteRecord:
    token: str
    session_name: str
    created_by: str
    read_only: bool
    expires_at: float
    uses_left: int = 1


class InviteManager:
    """Thread-safe generator and validator for unique session invite tokens."""

    def __init__(self):
        self._invites: Dict[str, InviteRecord] = {}
        self._lock = threading.Lock()

    def create_invite(
        self,
        session_name: str,
        created_by: str,
        read_only: bool = True,
        ttl_seconds: int = 3600,
        max_uses: int = 1,
    ) -> InviteRecord:
        token = secrets.token_urlsafe(16)
        rec = InviteRecord(
            token=token,
            session_name=session_name,
            created_by=created_by,
            read_only=read_only,
            expires_at=time.monotonic() + max(60, ttl_seconds),
            uses_left=max(1, max_uses),
        )
        with self._lock:
            self._purge_expired_locked()
            self._invites[token] = rec
        return rec

    def redeem(self, token: str) -> Optional[InviteRecord]:
        with self._lock:
            self._purge_expired_locked()
            rec = self._invites.get(token)
            if not rec:
                return None
            rec.uses_left -= 1
            if rec.uses_left <= 0:
                del self._invites[token]
            return rec

    def _purge_expired_locked(self):
        now = time.monotonic()
        expired = [k for k, v in self._invites.items() if v.expires_at <= now]
        for k in expired:
            del self._invites[k]
