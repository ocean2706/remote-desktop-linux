#!/usr/bin/env python3
"""Linux RDP Client — connects to rdp_server.py with Windows-like session behavior.

Usage:
    ./rdp_client.py --host <server-ip> [--session alice] [--console] [--password P@ssw0rd]

Uses tkinter for display (built into Python) and captures local keyboard/mouse events.
For production, replace the tkinter rendering with pygame/Qt for better performance.
"""

import hashlib
import socket
import ssl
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
    parser.add_argument("--username", "-u", default="")
    parser.add_argument("--password", default=None)
    parser.add_argument("--invite", default="")
    parser.add_argument("--read-only", action="store_true", default=False)
    parser.add_argument("--tls", action="store_true", default=False, help="Enable TLS")
    parser.add_argument("--tls-ca", default=None, help="CA bundle PEM for TLS")

    # Display options (mirrors server tunables)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--quality", type=int, default=85)

    return parser.parse_args()


class RDPClient:
    """Full client implementing the protocol + display + input capture."""

    def __init__(self, host: str, port: int = 3389, use_tls: bool = False, tls_ca: str | None = None):
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.tls_ca = tls_ca
        self.sock: socket.socket | None = None
        self._running = False
        self._fb = bytearray()
        self._fb_size = (0, 0)

    def connect(self) -> bool:
        """Open TCP (optionally TLS) connection to the server."""
        try:
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.connect((self.host, self.port))
            if self.use_tls:
                ctx = ssl.create_default_context(cafile=self.tls_ca)
                if not self.tls_ca:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
            else:
                self.sock = raw_sock
            print(f"[client] Connected to {self.host}:{self.port}{' (TLS)' if self.use_tls else ''}")
            return True
        except (ConnectionRefusedError, OSError) as e:
            print(f"[client] Connection failed: {e}")
            return False

    def authenticate(self, password: str | None = None, username: str = "",
                     session_name: str = "", read_only: bool = False, invite_token: str = "") -> bool:
        """Perform auth handshake if server requires it."""
        if not password and not invite_token:
            return True

        try:
            decoded = self._recv_frame(timeout=5.0)
            if not decoded:
                return False
            ftype, _ = decoded
            if ftype != proto.FrameType.AUTH_REQUEST:
                return False

            if username or invite_token:
                resp_payload = proto.encode_auth_credentials(
                    username=username,
                    password=password or "",
                    session_name=session_name,
                    read_only=read_only,
                    invite_token=invite_token,
                )
            else:
                pw_hash = hashlib.sha256(password.encode()).hexdigest().encode()
                resp_payload = struct.pack("<I", 0) + pw_hash

            self.sock.sendall(proto.encode_frame(proto.FrameType.AUTH_RESPONSE, resp_payload))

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
                            if (frame.width, frame.height) != self._fb_size:
                                self._fb = bytearray(frame.width * frame.height * 3)
                                self._fb_size = (frame.width, frame.height)
                            proto.apply_dirty_tiles(
                                self._fb, frame.width, frame.height,
                                frame.dirty_rects, frame.image_data,
                            )
                            on_frame(frame.width, frame.height, bytes(self._fb))
                        except Exception as e:
                            print(f"[client] Frame decode error: {e}")

                    elif ftype == proto.FrameType.PING:
                        self.sock.sendall(proto.encode_frame(proto.FrameType.PONG, b"pong"))

                    elif ftype == proto.FrameType.CLIPBOARD_SET and getattr(self, "on_clipboard", None):
                        self.on_clipboard(proto.decode_clipboard(payload))

                    elif ftype == proto.FrameType.INVITE_TOKEN:
                        print(f"[client] Invite token: {payload.decode('utf-8', errors='replace')}", flush=True)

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

    def send_clipboard(self, text: str):
        try:
            self.sock.sendall(proto.encode_frame(
                proto.FrameType.CLIPBOARD_SET, proto.encode_clipboard(text)
            ))
        except (BrokenPipeError, OSError):
            pass

    def request_clipboard(self):
        try:
            self.sock.sendall(proto.encode_frame(proto.FrameType.CLIPBOARD_REQUEST, b""))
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
        from PIL import Image
        HAS_PIL = True
    except ImportError:
        HAS_PIL = False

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

        canvas.create_text(
            20, 20, anchor=tk.NW, fill="#d0d0d0",
            text=f"Connected to {client.host}:{client.port} — waiting for screen frames..."
        )

        photo = None  # hold reference to prevent GC
        first_frame_logged = False
        view_geom = {"w": 1, "h": 1, "draw_w": 1, "draw_h": 1, "off_x": 0, "off_y": 0}

        def update_ui(width: int, height: int, pixel_data: bytes):
            nonlocal photo, first_frame_logged
            try:
                if not root.winfo_exists():
                    return
                if not first_frame_logged:
                    first_frame_logged = True
                    print(f"[client] First frame received: {width}x{height} ({len(pixel_data)} bytes)", flush=True)

                win_w = max(1, canvas.winfo_width())
                win_h = max(1, canvas.winfo_height())

                draw_w, draw_h = width, height
                rgb_bytes = pixel_data
                if HAS_PIL and win_w > 1 and win_h > 1 and (win_w != width or win_h != height):
                    ratio = min(win_w / width, win_h / height)
                    draw_w = max(1, int(width * ratio))
                    draw_h = max(1, int(height * ratio))
                    img = Image.frombytes("RGB", (width, height), pixel_data)
                    img = img.resize((draw_w, draw_h), Image.BILINEAR)
                    rgb_bytes = img.tobytes("raw", "RGB")

                ppm = f"P6\n{draw_w} {draw_h}\n255\n".encode("ascii") + rgb_bytes
                photo = tk.PhotoImage(data=ppm, format="PPM")

                off_x = max(0, (win_w - draw_w) // 2)
                off_y = max(0, (win_h - draw_h) // 2)
                view_geom.update(w=width, h=height, draw_w=draw_w, draw_h=draw_h, off_x=off_x, off_y=off_y)

                canvas.delete("all")
                canvas.create_image(win_w // 2, win_h // 2, image=photo, anchor=tk.CENTER)
            except Exception as e:
                print(f"[render] Error updating display: {e}")

        def map_coords(cx: int, cy: int) -> tuple[int, int]:
            rx = int((cx - view_geom["off_x"]) * view_geom["w"] / max(1, view_geom["draw_w"]))
            ry = int((cy - view_geom["off_y"]) * view_geom["h"] / max(1, view_geom["draw_h"]))
            rx = max(0, min(view_geom["w"] - 1, rx))
            ry = max(0, min(view_geom["h"] - 1, ry))
            return rx, ry

        def on_frame(width, height, pixel_data):
            if client._running:
                try:
                    root.after(0, update_ui, width, height, pixel_data)
                except tk.TclError:
                    pass

        # ── Input capture via tkinter bindings ────────────────────────
        def on_mouse_move(event):
            rx, ry = map_coords(event.x, event.y)
            client.send_mouse_move(rx, ry)

        def on_press(event):
            rx, ry = map_coords(event.x, event.y)
            client.send_mouse_move(rx, ry)
            button = {1: 1, 2: 2, 3: 3}.get(event.num, 1)
            client.send_mouse_click(button, True)

        def on_release(event):
            button = {1: 1, 2: 2, 3: 3}.get(event.num, 1)
            client.send_mouse_click(button, False)

        def _keysym_from_event(event) -> int:
            ks = getattr(event, "keysym_num", 0)
            if ks and ks != 0:
                return int(ks) & 0xFFFF
            if event.char:
                return ord(event.char)
            return int(getattr(event, "keycode", 0)) & 0xFFFF

        def on_key(event):
            client.send_key_down(_keysym_from_event(event))

        def on_key_release(event):
            client.send_key_up(_keysym_from_event(event))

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

    client = RDPClient(args.host, args.port, use_tls=args.tls, tls_ca=args.tls_ca)
    if not client.connect():
        sys.exit(1)

    if not client.authenticate(
        args.password,
        username=args.username,
        session_name=args.session_name or "",
        read_only=args.read_only,
        invite_token=args.invite,
    ):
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
