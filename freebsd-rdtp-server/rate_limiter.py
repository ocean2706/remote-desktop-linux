"""Per-IP authentication rate limiter to mitigate brute-force PAM attempts."""

import threading
import time
from collections import defaultdict


class AuthRateLimiter:
    """Tracks failed auth attempts per IP and enforces temporary lockouts."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 60, lockout_seconds: int = 120):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def is_blocked(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(ip, 0.0)
            if until > now:
                return True
            if until:
                del self._locked_until[ip]
            return False

    def record_failure(self, ip: str):
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_seconds
            recent = [t for t in self._failures[ip] if t > cutoff]
            recent.append(now)
            self._failures[ip] = recent
            if len(recent) >= self.max_failures:
                self._locked_until[ip] = now + self.lockout_seconds
                self._failures[ip].clear()

    def record_success(self, ip: str):
        with self._lock:
            self._failures.pop(ip, None)
            self._locked_until.pop(ip, None)
