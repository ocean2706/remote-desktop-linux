"""Connection Broker & RDS Session Registry backed by SQLite."""

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List

DEFAULT_DB_FILE = Path("/tmp/linuxrdp-sessions.db")


@dataclass
class BrokerSession:
    session_id: str
    owner: str
    display: str
    port: int
    is_console: bool = False
    state: str = "Active"
    created_at: float = 0.0
    last_activity: float = 0.0
    disconnected_at: float = 0.0


class SessionBroker:
    """SQLite-backed session registry enforcing per-user limits and RDS timeouts."""

    def __init__(
        self,
        db_file: Path = DEFAULT_DB_FILE,
        max_per_user: int = 3,
        idle_timeout_sec: int = 1800,
        disconnect_ttl_sec: int = 7200,
    ):
        self.db_file = db_file
        self.max_per_user = max_per_user
        self.idle_timeout_sec = idle_timeout_sec
        self.disconnect_ttl_sec = disconnect_ttl_sec
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_file), timeout=5.0)

    def _init_db(self):
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    display TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    is_console INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'Active',
                    created_at REAL NOT NULL,
                    last_activity REAL NOT NULL,
                    disconnected_at REAL NOT NULL DEFAULT 0.0
                )
                """
            )

    def register(self, session_id: str, owner: str, display: str, port: int, is_console: bool = False) -> BrokerSession:
        now = time.time()
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if not is_console and not exists:
                count = conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE owner = ? AND is_console = 0",
                    (owner,),
                ).fetchone()[0]
                if count >= self.max_per_user:
                    raise RuntimeError(f"User {owner!r} reached max {self.max_per_user} sessions")

            conn.execute(
                """
                INSERT INTO sessions (session_id, owner, display, port, is_console, state, created_at, last_activity, disconnected_at)
                VALUES (?, ?, ?, ?, ?, 'Active', ?, ?, 0.0)
                ON CONFLICT(session_id) DO UPDATE SET
                    state='Active', last_activity=excluded.last_activity, disconnected_at=0.0
                """,
                (session_id, owner, display, port, int(is_console), now, now),
            )
            return BrokerSession(
                session_id=session_id, owner=owner, display=display, port=port,
                is_console=is_console, state="Active", created_at=now, last_activity=now,
            )

    def mark_disconnected(self, session_id: str):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET state='Disconnected', disconnected_at=? WHERE session_id=?",
                (now, session_id),
            )

    def list_for_user(self, owner: str) -> List[BrokerSession]:
        with self._lock, self._connect() as conn:
            cutoff = time.time() - self.disconnect_ttl_sec
            conn.execute(
                "DELETE FROM sessions WHERE state='Disconnected' AND disconnected_at > 0 AND disconnected_at < ?",
                (cutoff,),
            )
            rows = conn.execute(
                "SELECT session_id, owner, display, port, is_console, state, created_at, last_activity, disconnected_at "
                "FROM sessions WHERE owner = ?",
                (owner,),
            ).fetchall()
            return [
                BrokerSession(
                    session_id=r[0], owner=r[1], display=r[2], port=r[3],
                    is_console=bool(r[4]), state=r[5], created_at=r[6],
                    last_activity=r[7], disconnected_at=r[8],
                )
                for r in rows
            ]
