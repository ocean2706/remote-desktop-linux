#!/usr/bin/env python3
"""Linux RDP Client — connects to rdp_server.py with Windows-like session behavior.

Usage:
    ./rdp_client.py --host <server-ip> [--session alice] [--console] [--password P@ssw0rd]

Uses tkinter for display (built into Python) and captures local keyboard/mouse events.
For production, replace the tkinter rendering with pygame/Qt for better performance.
"""

import hashlib
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import protocol as proto


def parse_args():
    import argparse
    parser = argparse.ArgumentParser(description="Linux RDP Client")
    parser.add_argument("--host", required=True, help="Server IP/hostname")
    parser.add_argument("--port", type=int, default=3389)
    parser.add_argument("--session", "--s", dest="session_name", default=None)
    parser.add_argument("--console", action="store_true", default=False)
    parser.add_argument("--password", default=None)

    # Display options (mirrors server tunables)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--quality", type=int, default=85)

    return parser.parse_args()


class RDPClient:
    """Full client implementing the protocol + display + input capture."""

    def __init__(self, host: str, port: int = 3389):
        self.host = host
        self.port = port
        self.sock: socket.socket | None = None
        self._running = False

    def connect(self) -> bool:
        """Open TCP connection to the server."""
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.connect((self.host, self.port))
            print(f"[client] Connected to {self.host}:{self.port}")
            return True
        except (ConnectionRefusedError, OSError) as e:
            print(f"[client] Connection failed: {e}")
            return False

    def authenticate(self, password: str | None = None) -> bool:
        """Perform auth handshake if server requires it."""
        if not password:
            # Skip auth — either no auth required or user didn't provide one
            return True

        try:
            # Receive AUTH_REQUEST from server
            data = self._recv_exact(10)
            if not data:
                return False
            ftype, payload = proto.decode_frame(data)
            if ftype != proto.FrameType.AUTH_REQUEST:
                return False

            # Build response: hash(password) as the "password"
            pw_hash = hashlib.sha256(password.encode()).digest()
            resp_payload = struct.pack("<I", 0) + pw_hash  # session_id=0 is fine for simple auth
            self.sock.send(proto.encode_frame(proto.FrameType.AUTH_RESPONSE, resp_payload))

            # Wait for AUTH_OK or AUTH_FAIL
            data = self._recv_exact(10)
            if not data:
                return False
            ftype2, _ = proto.decode_frame(data)
            return ftype2 == proto.FrameType.AUTH_OK

        except (struct.error, ConnectionError):
            return False

    def run_session(self, on_frame=None):
        """Main session loop — receive frames and forward input.

        `on_frame` is a callback receiving (width, height, pixels) tuples.
        The default tkinter renderer in main() passes one to this.
        """
        self._running = True

        while self._running:
            try:
                # Non-blocking receive for both screen frames and input responses
                data = self._recv_available(65536)
                if not data:
                    break

                offset = 0
                while offset < len(data):
                    frame_data = data[offset:]
                    result = proto.decode_frame(frame_data)
                    if not result:
                        break

                    ftype, payload = result
                    offset += 10 + len(payload)

                    if ftype == proto.FrameType.SCREEN_FRAME and on_frame:
                        try:
                            frame = proto.decode_screen_frame(payload)
                            on_frame(frame.width, frame.height, frame.image_data)
                        except Exception as e:
                            print(f"[client] Frame decode error: {e}")

                    elif ftype == proto.FrameType.PING:
                        self.sock.send(proto.encode_frame(proto.FrameType.PONG, b"pong"))

            except ConnectionError:
                break

        if self.sock:
            self._running = False

    def send_mouse_move(self, x: int, y: int):
        """Send mouse position to server."""
        try:
            self.sock.send(proto.encode_frame(
                proto.FrameType.MOUSE_MOVE, proto.encode_mouse_move(x, y)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_mouse_click(self, button: int, pressed: bool):
        """Send mouse button event to server."""
        try:
            self.sock.send(proto.encode_frame(
                proto.FrameType.MOUSE_CLICK, proto.encode_mouse_click(0, 0, button, pressed)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_key_down(self, keycode: int):
        try:
            self.sock.send(proto.encode_frame(
                proto.FrameType.KEY_DOWN, proto.encode_key_event(keycode, True)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_key_up(self, keycode: int):
        try:
            self.sock.send(proto.encode_frame(
                proto.FrameType.KEY_UP, proto.encode_key_event(keycode, False)
            ))
        except (BrokenPipeError, OSError):
            pass

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass

    # ── Socket helpers ───────────────────────────────────────────────────

    def _recv_exact(self, n: int) -> bytes | None:
        """Receive exactly N bytes."""
        import select
        buf = b""
        while len(buf) < n:
            ready, _, _ = select.select([self.sock], [], [], 1.0)
            if not ready:
                return None
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _recv_available(self, max_n: int) -> bytes | None:
        """Receive whatever's available right now."""
        import select
        ready, _, _ = select.select([self.sock], [], [], 0.1)
        if not ready:
            return b""
        try:
            data = self.sock.recv(max_n)
            return data if data else None
        except (ConnectionError, OSError):
            return None


# ── Tkinter-based display renderer ──────────────────────────────────────────

try:
    import tkinter as tk
    from PIL import Image, ImageTk

    def render_loop(client: RDPClient):
        """Main loop with tkinter window for display."""
        root = tk.Tk()
        root.title(f"Remote Desktop — {client.host}:{client.port}")
        root.protocol("WM_DELETE_WINDOW", lambda: (setattr(client, '_running', False), root.destroy()))

        canvas = tk.Canvas(root, highlightthickness=0)
        canvas.pack(fill=tk.BOTH, expand=True)

        photo = None  # hold reference to prevent GC

        def on_frame(width, height, pixel_data):
            nonlocal photo
            try:
                img = Image.frombytes("RGB", (width, height), pixel_data)
                # Resize to fit window if needed
                win_w, win_h = root.winfo_width(), root.winfo_height()
                if win_w > 0 and win_h > 0:
                    ratio = min(win_w / width, win_h / height)
                    img = img.resize((int(width * ratio), int(height * ratio)), Image.LANCZOS)

                photo = ImageTk.PhotoImage(img)
                canvas.delete("all")
                canvas.create_image(width // 2, height // 2, image=photo, anchor=tk.CENTER)
            except Exception as e:
                print(f"[render] Error updating display: {e}")

        # ── Input capture via tkinter bindings ────────────────────────
        def on_mouse_move(event):
            client.send_mouse_move(event.x, event.y)

        def on_click(event):
            pressed = "Press" in event.type  # ButtonPress vs ButtonRelease
            button = {1: 1, 2: 2, 3: 3}.get(event.num, 1)
            client.send_mouse_click(button, pressed)

        def on_key(event):
            # Tkinter gives us keysym; for simplicity we send it as a virtual keycode.
            # A production client would map keysyms to X11 keycodes server-side or via protocol negotiation.
            client.send_key_down(ord(event.char) if event.char else 0)

        def on_key_release(event):
            client.send_key_up(ord(event.char) if event.char else 0)

        canvas.bind("<Motion>", on_mouse_move)
        canvas.bind("<Button-1>", on_click)
        canvas.bind("<ButtonRelease-1>", on_click)
        canvas.bind("<Button-3>", on_click)   # right click
        canvas.bind("<ButtonRelease-3>", on_click)
        canvas.bind("<KeyPress>", on_key)
        canvas.bind("<KeyRelease>", on_key_release)

        print(f"[client] Window opened — move mouse and type to interact")
        root.mainloop()

except ImportError:
    def render_loop(client):
        """Fallback: headless mode, just show a message."""
        print("[client] PIL/tkinter not available; running in headless receive-only mode")
        count = 0
        while client._running:
            time.sleep(1)
            count += 1
        print(f"[client] Session ended after {count} seconds")


# ── Entry point ─────────────────────────────────────────────────────────────

def main():
    args = parse_args()

    client = RDPClient(args.host, args.port)
    if not client.connect():
        sys.exit(1)

    if not client.authenticate(args.password):
        print("[client] Authentication failed")
        client.close()
        sys.exit(1)

    try:
        render_loop(client)
    except KeyboardInterrupt:
        pass
    finally:
        client.close()


if __name__ == "__main__":
    main()
