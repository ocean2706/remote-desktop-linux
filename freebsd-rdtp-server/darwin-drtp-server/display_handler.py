"""Darwin (macOS) display handler."""

from typing import Optional, Tuple
from config import ServerConfig


class DisplayNotFoundError(Exception):
    pass


class HeadlessGnomeSession:
    def __init__(self, session_name: str, width: int = 1400, height: int = 1050):
        self.session_name = session_name
        self.width = width
        self.height = height
        self.dbus_addr: Optional[str] = None

    def start(self) -> str:
        return "quartz:0"

    def stop(self):
        pass


class XvfbManager:
    def __init__(self, width: int = 1920, height: int = 1080, depth: int = 24):
        self.width = width
        self.height = height
        self.depth = depth
        self.display = "quartz:0"
        self.pid = 0

    def start(self) -> str:
        return "quartz:0"

    def stop(self):
        pass


def find_existing_display() -> Tuple[Optional[str], Optional[int]]:
    return "quartz:0", 0


def probe_display(config: ServerConfig) -> Tuple[Optional[str], Optional[int]]:
    return "quartz:0", 0


def detect_any_x_server() -> bool:
    return True
