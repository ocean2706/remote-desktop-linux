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
            # Receive AUTH_REQUEST frame from server
            decoded = self._recv_frame(timeout=5.0)
            if not decoded:
                return False
            ftype, _ = decoded
            if ftype != proto.FrameType.AUTH_REQUEST:
                return False

            # Build response: SHA-256 hex digest matching rdp_server.py
            pw_hash = hashlib.sha256(password.encode()).hexdigest().encode()
            resp_payload = struct.pack("<I", 0) + pw_hash
            self.sock.sendall(proto.encode_frame(proto.FrameType.AUTH_RESPONSE, resp_payload))

            # Wait for AUTH_OK or AUTH_FAIL
            decoded2 = self._recv_frame(timeout=5.0)
            if not decoded2:
                return False
            ftype2, _ = decoded2
            return ftype2 == proto.FrameType.AUTH_OK

        except (struct.error, ConnectionError, proto.ProtocolError):
            return False

    def run_session(self, on_frame=None):
        """Main session loop — receive frames and forward input.

        `on_frame` is a callback receiving (width, height, pixels) tuples.
        """
        self._running = True
        recv_buf = bytearray()

        while self._running:
            try:
                chunk = self._recv_available(65536)
                if chunk is None:
                    break
                if chunk:
                    recv_buf.extend(chunk)

                while len(recv_buf) >= 10:
                    result = proto.decode_frame(bytes(recv_buf))
                    if not result:
                        break

                    ftype, payload = result
                    del recv_buf[:10 + len(payload)]

                    if ftype == proto.FrameType.SCREEN_FRAME and on_frame:
                        try:
                            frame = proto.decode_screen_frame(payload)
                            on_frame(frame.width, frame.height, frame.image_data)
                        except Exception as e:
                            print(f"[client] Frame decode error: {e}")

                    elif ftype == proto.FrameType.PING:
                        self.sock.sendall(proto.encode_frame(proto.FrameType.PONG, b"pong"))

            except (ConnectionError, proto.ProtocolError) as e:
                print(f"[client] Session error: {e}")
                break

        self._running = False

    def send_mouse_move(self, x: int, y: int):
        """Send mouse position to server."""
        try:
            self.sock.sendall(proto.encode_frame(
                proto.FrameType.MOUSE_MOVE, proto.encode_mouse_move(x, y)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_mouse_click(self, button: int, pressed: bool):
        """Send mouse button event to server."""
        try:
            self.sock.sendall(proto.encode_frame(
                proto.FrameType.MOUSE_CLICK, proto.encode_mouse_click(0, 0, button, pressed)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_key_down(self, keycode: int):
        try:
            self.sock.sendall(proto.encode_frame(
                proto.FrameType.KEY_DOWN, proto.encode_key_event(keycode, True)
            ))
        except (BrokenPipeError, OSError):
            pass

    def send_key_up(self, keycode: int):
        try:
            self.sock.sendall(proto.encode_frame(
                proto.FrameType.KEY_UP, proto.encode_key_event(keycode, False)
            ))
        except (BrokenPipeError, OSError):
            pass

    def close(self):
        self._running = False
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass

    # ── Socket helpers ───────────────────────────────────────────────────

    def _recv_exact(self, n: int, timeout: float = 5.0) -> bytes | None:
        """Receive exactly N bytes."""
        import select
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while len(buf) < n:
            remaining = max(0.0, deadline - time.monotonic())
            if remaining == 0.0:
                return None
            ready, _, _ = select.select([self.sock], [], [], min(1.0, remaining))
            if not ready:
                continue
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _recv_frame(self, timeout: float = 5.0) -> tuple[int, bytes] | None:
        """Receive a complete protocol frame."""
        header = self._recv_exact(10, timeout=timeout)
        if not header:
            return None
        _, _, ftype, plen = struct.unpack("<4sBBI", header)
        payload = self._recv_exact(plen, timeout=timeout) if plen > 0 else b""
        if payload is None:
            return None
        return proto.decode_frame(header + payload)

    def _recv_available(self, max_n: int) -> bytes | None:
        """Receive whatever's available right now. Returns b'' on idle, None on EOF/error."""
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

    try:
        from PIL import Image, ImageTk
        HAS_PIL_TK = True
    except ImportError:
        HAS_PIL_TK = False

    def render_loop(client: RDPClient):
        """Main loop with tkinter window for display."""
        root = tk.Tk()
        root.title(f"Remote Desktop — {client.host}:{client.port}")
        root.geometry("1280x720")
        root.configure(bg="black")

        def on_close():
            client.close()
            root.destroy()

        root.protocol("WM_DELETE_WINDOW", on_close)

        canvas = tk.Canvas(root, bg="black", highlightthickness=0)
        canvas.pack(fill=tk.BOTH, expand=True)
        canvas.focus_set()

        status_text = canvas.create_text(
            20, 20, anchor=tk.NW, fill="#d0d0d0",
            text=f"Connected to {client.host}:{client.port} — waiting for screen frames..."
        )

        photo = None  # hold reference to prevent GC
        remote_size = [1, 1]

        def update_ui(width: int, height: int, pixel_data: bytes):
            nonlocal photo
            try:
                if not root.winfo_exists():
                    return
                remote_size[0] = max(1, width)
                remote_size[1] = max(1, height)
                win_w = max(1, canvas.winfo_width())
                win_h = max(1, canvas.winfo_height())

                if HAS_PIL_TK:
                    img = Image.frombytes("RGB", (width, height), pixel_data)
                    if win_w > 1 and win_h > 1 and (win_w != width or win_h != height):
                        ratio = min(win_w / width, win_h / height)
                        img = img.resize((max(1, int(width * ratio)), max(1, int(height * ratio))), Image.LANCZOS)
                    photo = ImageTk.PhotoImage(img)
                else:
                    ppm = f"P6\n{width} {height}\n255\n".encode("ascii") + pixel_data
                    photo = tk.PhotoImage(data=ppm, format="PPM")

                canvas.delete("all")
                canvas.create_image(win_w // 2, win_h // 2, image=photo, anchor=tk.CENTER)
            except Exception as e:
                print(f"[render] Error updating display: {e}")

        def on_frame(width, height, pixel_data):
            if client._running:
                try:
                    root.after(0, update_ui, width, height, pixel_data)
                except tk.TclError:
                    pass

        # ── Input capture via tkinter bindings ────────────────────────
        def on_mouse_move(event):
            client.send_mouse_move(max(0, event.x), max(0, event.y))

        def on_press(event):
            button = {1: 1, 2: 2, 3: 3}.get(event.num, 1)
            client.send_mouse_click(button, True)

        def on_release(event):
            button = {1: 1, 2: 2, 3: 3}.get(event.num, 1)
            client.send_mouse_click(button, False)

        def on_key(event):
            client.send_key_down(ord(event.char) if event.char else event.keycode)

        def on_key_release(event):
            client.send_key_up(ord(event.char) if event.char else event.keycode)

        canvas.bind("<Motion>", on_mouse_move)
        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<ButtonRelease-1>", on_release)
        canvas.bind("<ButtonPress-2>", on_press)
        canvas.bind("<ButtonRelease-2>", on_release)
        canvas.bind("<ButtonPress-3>", on_press)
        canvas.bind("<ButtonRelease-3>", on_release)
        canvas.bind("<KeyPress>", on_key)
        canvas.bind("<KeyRelease>", on_key_release)

        recv_thread = threading.Thread(target=client.run_session, args=(on_frame,), daemon=True)
        recv_thread.start()

        print("[client] Window opened — waiting for frames")
        root.mainloop()

except ImportError:
    def render_loop(client):
        """Fallback: headless mode."""
        print("[client] tkinter not available; running in headless receive-only mode")
        client.run_session(on_frame=lambda w, h, data: print(f"[client] Received frame {w}x{h} ({len(data)} bytes)"))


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
