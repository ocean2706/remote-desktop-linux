#!/usr/bin/env python3
"""Linux RDP Server — Windows session semantics.

Usage:
    ./rdp_server.py --console              # attach to physical display (mstsc /console)
    ./rdp_server.py --session alice        # attach to Alice's existing desktop
    ./rdp_server.py --headless             # auto-spawn Xvfb, virtual sessions only
    ./rdp_server.py --password s3cret      # require auth password

Listens on port 3389 (matching Windows RDP default).
"""

import hashlib
import os
import select
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path

# Ensure we can import sibling modules regardless of cwd
sys.path.insert(0, str(Path(__file__).parent))

from config import ServerConfig, parse_args
from session_manager import SessionManager
from screen_capture import ScreenCapture
from input_forwarder import InputForwarder, MouseButton
import protocol as proto


class RDPServer:
    """Main server: ties session manager + capture + input into a TCP listener."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.session_mgr = SessionManager(config)
        self.capture: ScreenCapture | None = None
        self.input_fwd: InputForwarder | None = None
        self._running = False
        self._server_thread: threading.Thread | None = None

    def start(self):
        """Initialize display/session and begin listening."""
        print("=" * 60)
        print("Linux RDP Server — Windows session semantics")
        print("=" * 60)
        print(f"Mode:      {'CONSOLE' if self.config.session.is_console else 'SESSION'}")
        print(f"Headless:  {self.config.headless}")
        print(f"Session:   {self.config.session.name!r}")

        # 1. Resolve display and prepare session
        display = self.session_mgr.initialize()
        print(f"Display:   {display or '(none — will spawn Xvfb)'}")

        if not display:
            display = self.session_mgr.xvfb.display if self.session_mgr.xvfb else ":0"

        # 2. Initialize capture and input on that display
        try:
            self.capture = ScreenCapture(display, self.config.xfb_width, self.config.xfb_height)
            self.capture.connect()
            print(f"[capture] Connected to {display}")
        except Exception as e:
            print(f"WARNING: Capture init failed ({e}); running in passthrough mode")

        try:
            self.input_fwd = InputForwarder(display)
            self.input_fwd.connect()
            print(f"[input]   Forwarder connected to {display}")
        except Exception as e:
            print(f"WARNING: Input forwarder init failed ({e})")

        # 3. Start TCP listener
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.config.host, self.config.port))
        sock.listen(5)
        sock.settimeout(0.5)  # so we can check _running flag periodically

        print(f"\nListening on {self.config.host}:{self.config.port}")
        print("Press Ctrl+C to stop\n")

        self._running = True
        signal.signal(signal.SIGINT, lambda *_: self.stop())
        signal.signal(signal.SIGTERM, lambda *_: self.stop())

        # Main accept loop
        while self._running:
            try:
                client_sock, addr = sock.accept()
                print(f"[server] Connection from {addr[0]}:{addr[1]}")
                t = threading.Thread(target=self._handle_client, args=(client_sock, addr), daemon=True)
                t.start()
            except socket.timeout:
                continue
            except OSError:
                break

        sock.close()

    def stop(self):
        """Gracefully shut down."""
        print("\n[server] Shutting down...")
        self._running = False
        self.session_mgr.shutdown()

    # ── Protocol detection and error handling ────────────────────────────

    def _detect_protocol(self, sock: socket.socket) -> str | None:
        """Detect if client speaks standard RDP or our custom protocol.
        
        Returns 'rdp' for standard RDP clients,
                'custom' for our native protocol,
                None if detection fails (socket closed).
        """
        try:
            # Peek at first few bytes without consuming them
            data = sock.recv(16, socket.MSG_PEEK)
            if not data:
                return None  # Client disconnected immediately

            # Check for our custom protocol magic: b"RDP\x03"
            if len(data) >= 4 and data[:4] == proto.MAGIC:
                return 'custom'

            # Standard RDP starts with TPKT header: 0x03 0x00 (version=3, length)
            if len(data) >= 2 and data[0:1] == b'\x03' and data[1:2] in (b'\x00', b'\x87'):
                return 'rdp'

            # Unknown protocol - timeout and close
            print(f"[server] Unknown protocol from {sock.getpeername()} - closing")
            sock.close()
            return None

        except (BlockingIOError, OSError):
            return None  # No data available yet
        except Exception as e:
            print(f"[server] Protocol detection error: {e}")
            sock.close()
            return None

    def _send_error_message(self, sock: socket.socket, message: bytes):
        """Send a plain-text error message and close the connection."""
        try:
            # Send length prefix + message (simple protocol)
            header = struct.pack('!I', len(message))
            sock.sendall(header + message)
        except Exception:
            pass
        finally:
            sock.close()

    # ── Client connection handler ────────────────────────────────────────

    def _handle_client(self, client_sock: socket.socket, addr):
        """Handle one client connection end-to-end."""
        try:
            # Detect protocol type (RDP vs custom)
            proto_type = self._detect_protocol(client_sock)
            if not proto_type:
                return  # _detect_protocol handles disconnect

            if proto_type == 'rdp':
                print(f"[client {addr[0]}] Standard RDP client detected — not supported")
                print(f"[client {addr[0]}] Use native client: python3 rdp_client.py --host {self.config.host} --port {self.config.port}")
                self._send_error_message(client_sock, b"This server uses a custom protocol. Please use the native Python client (rdp_client.py) instead of Remmina/mstsc.")
                return

            # Phase 1: Authentication (custom protocol)
            if not self._authenticate(client_sock):
                return

            client_sock.settimeout(None)  # no timeout during active session

            # Phase 2: Active session loop
            print(f"[client {addr[0]}] Authenticated — entering session")
            self._session_loop(client_sock, addr)

        except proto.ProtocolError as e:
            print(f"[client {addr[0]}] Protocol error: {e}")
        except ConnectionResetError:
            pass
        except Exception as e:
            print(f"[client {addr[0]}] Unexpected error: {e}")
        finally:
            client_sock.close()

    def _authenticate(self, sock: socket.socket) -> bool:
        """Run the auth handshake."""
        if not self.config.require_auth and not self.config.auth_password:
            # No auth required — skip immediately
            return True

        if not self.config.auth_password:
            return False  # require_auth without password is a misconfiguration

        try:
            # Server sends AUTH_REQUEST with session ID + challenge
            sock.send(proto.encode_frame(proto.FrameType.AUTH_REQUEST,
                                         proto.encode_auth_request(self.session_mgr._next_session_id)))

            # Client responds with password hash
            data = self._recv_exact(sock, 10)
            if not data:
                return False
            ftype, payload = proto.decode_frame(data)
            if ftype != proto.FrameType.AUTH_RESPONSE:
                return False

            _, pw_hash = proto.decode_auth_response(payload)
            # Simple comparison (in production this would be SHA-256 of challenge+password)
            expected_hash = hashlib.sha256(self.config.auth_password.encode()).hexdigest().encode()
            if pw_hash != expected_hash:
                sock.send(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"wrong password"))
                return False

            sock.send(proto.encode_frame(proto.FrameType.AUTH_OK, b"\x01"))
            return True

        except (struct.error, ConnectionError):
            return False

    def _session_loop(self, client_sock: socket.socket, addr):
        """Main loop during an active session — capture → send, read input events."""
        last_frame_time = 0.0
        frame_interval = 1.0 / self.config.capture_fps

        while True:
            # Try to read any pending input from client (non-blocking)
            try:
                data = self._recv_available(client_sock, 4096)
            except ConnectionError:
                return

            if data:
                self._process_input(data, client_sock)

            # Periodically send screen updates
            now = time.monotonic()
            if now - last_frame_time >= frame_interval and self.capture:
                frame = self.capture.capture()
                if frame:
                    encoded = proto.encode_screen_frame(
                        proto.ScreenFrame(
                            width=frame.width, height=frame.height,
                            bpp=24, dirty_rects=[proto.DirtyRect(0, 0, frame.width, frame.height)],
                            image_data=frame.data,
                        ),
                        compressed=self.config.enable_compression,
                    )
                    try:
                        client_sock.send(proto.encode_frame(proto.FrameType.SCREEN_FRAME, encoded))
                        last_frame_time = now
                    except ConnectionError:
                        return

            # Keepalive ping every ~15 seconds
            if int(now) % 15 == 0 and int(now) != int(last_frame_time):
                try:
                    client_sock.send(proto.encode_frame(proto.FrameType.PING, b""))
                except ConnectionError:
                    return

    def _process_input(self, data: bytes, sock: socket.socket):
        """Parse incoming input events from the client and inject into display."""
        offset = 0
        while offset < len(data):
            # Try to decode one frame; if incomplete we'll get None and stop
            frame_data = data[offset:]
            result = proto.decode_frame(frame_data)
            if not result:
                break

            ftype, payload = result
            offset += 10 + len(payload)

            try:
                if ftype == proto.FrameType.MOUSE_MOVE and self.input_fwd:
                    x, y = proto.decode_mouse_move(payload)
                    self.input_fwd.move_mouse(x, y)

                elif ftype == proto.FrameType.MOUSE_CLICK and self.input_fwd:
                    x, y, button, pressed = proto.decode_mouse_click(payload)
                    if pressed:
                        self.input_fwd.click(MouseButton(button))
                    else:
                        # Release — also handled via click with pressed=False
                        pass

                elif ftype == proto.FrameType.KEY_DOWN and self.input_fwd:
                    keycode, _ = proto.decode_key_event(payload)
                    self.input_fwd.key_down(keycode)

                elif ftype == proto.FrameType.KEY_UP and self.input_fwd:
                    keycode, _ = proto.decode_key_event(payload)
                    self.input_fwd.key_up(keycode)

                elif ftype == proto.FrameType.PING:
                    sock.send(proto.encode_frame(proto.FrameType.PONG, b"pong"))

            except Exception as e:
                print(f"[input] Error processing frame type {ftype}: {e}")

    # ── Socket helpers ───────────────────────────────────────────────────

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes | None:
        """Receive exactly N bytes from a socket."""
        buf = b""
        while len(buf) < n:
            try:
                chunk = sock.recv(n - len(buf))
                if not chunk:
                    return None  # connection closed
                buf += chunk
            except socket.timeout:
                return None
        return buf

    def _recv_available(self, sock: socket.socket, max_n: int) -> bytes | None:
        """Receive whatever is available (non-blocking), up to max_n."""
        import select
        ready, _, _ = select.select([sock], [], [], 0.01)
        if not ready:
            return b""
        try:
            return sock.recv(max_n) or b""
        except ConnectionError:
            return None


# ── Main entry point ────────────────────────────────────────────────────────

def main():
    config = parse_args()
    server = RDPServer(config)
    try:
        server.start()
    except KeyboardInterrupt:
        print("\n[server] Interrupted")
    finally:
        server.stop()


if __name__ == "__main__":
    main()
