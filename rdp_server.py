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
import ssl
import struct
import sys
import threading
import time
from pathlib import Path

# Ensure we can import sibling modules regardless of cwd
sys.path.insert(0, str(Path(__file__).parent))

from config import ServerConfig, parse_args
from display_handler import HeadlessGnomeSession
from session_manager import SessionManager
from screen_capture import MutterWaylandSession, ScreenCapture
from input_forwarder import InputForwarder, MouseButton
from auth_pam import authenticate_pam
from invite_manager import InviteManager
from rate_limiter import AuthRateLimiter
from session_broker import SessionBroker
import protocol as proto


class RDPServer:
    """Main server: ties session manager + capture + input into a TCP listener."""

    def __init__(self, config: ServerConfig):
        self.config = config
        self.session_mgr = SessionManager(config)
        self.capture: ScreenCapture | None = None
        self.input_fwd: InputForwarder | None = None
        self.invites = InviteManager()
        self.rate_limiter = AuthRateLimiter()
        self.broker = SessionBroker(max_per_user=config.max_sessions_per_user)
        self._virtual_sessions: dict[str, tuple[HeadlessGnomeSession, MutterWaylandSession, InputForwarder]] = {}
        self._virtual_lock = threading.Lock()
        self._ssl_ctx: ssl.SSLContext | None = None
        if config.tls_cert and config.tls_key:
            self._ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._ssl_ctx.load_cert_chain(certfile=config.tls_cert, keyfile=config.tls_key)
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
            self.input_fwd = InputForwarder(
                display,
                wayland_session=self.capture.wayland_session if self.capture else None,
            )
            self.input_fwd.connect()
            print(f"[input]   Forwarder connected to {display}")
        except Exception as e:
            print(f"WARNING: Input forwarder init failed ({e})")

        # 3. Start TCP listener (and optional Unix-socket fast path for co-located proxy)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.config.host, self.config.port))
        sock.listen(5)
        sock.settimeout(0.5)

        unix_sock_path = "/tmp/rdtp-server.sock"
        if os.path.exists(unix_sock_path):
            os.unlink(unix_sock_path)
        unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_sock.bind(unix_sock_path)
        unix_sock.listen(5)
        unix_sock.settimeout(0.5)

        print(f"\nListening on {self.config.host}:{self.config.port} and unix://{unix_sock_path}")
        print("Press Ctrl+C to stop\n")

        self._running = True
        signal.signal(signal.SIGINT, lambda *_: self.stop())
        signal.signal(signal.SIGTERM, lambda *_: self.stop())

        # Main accept loop
        while self._running:
            ready, _, _ = select.select([sock, unix_sock], [], [], 0.5)
            for srv_sock in ready:
                try:
                    client_sock, addr = srv_sock.accept()
                    peer = addr if isinstance(addr, tuple) else ("127.0.0.1", 0)
                    if self._ssl_ctx is not None and srv_sock is sock:
                        try:
                            client_sock = self._ssl_ctx.wrap_socket(client_sock, server_side=True)
                        except ssl.SSLError as e:
                            print(f"[server] TLS handshake failed from {peer[0]}: {e}")
                            client_sock.close()
                            continue
                    print(f"[server] Connection from {peer[0]}:{peer[1]}")
                    t = threading.Thread(target=self._handle_client, args=(client_sock, peer), daemon=True)
                    t.start()
                except OSError:
                    continue

        sock.close()
        unix_sock.close()

    def stop(self):
        """Gracefully shut down."""
        print("\n[server] Shutting down...")
        self._running = False
        if self.input_fwd:
            self.input_fwd.close()
        if self.capture:
            self.capture.close()
        self.session_mgr.shutdown()

    # ── Protocol detection and error handling ────────────────────────────

    def _detect_protocol(self, sock: socket.socket) -> str | None:
        """Detect if client speaks standard RDP or our custom protocol.

        Standard MS-RDP clients (Remmina/mstsc) send TPKT bytes immediately on connect,
        whereas our native client waits for frames when auth is disabled.
        """
        try:
            ready, _, _ = select.select([sock], [], [], 0.15)
            if not ready:
                return "custom"

            data = sock.recv(16, socket.MSG_PEEK)
            if not data:
                return None

            if len(data) >= 3 and data[:3] == b"RDT":
                return "custom"

            if len(data) >= 2 and data[0:1] == b"\x03" and data[1:2] in (b"\x00", b"\x87"):
                return "rdp"

            print(f"[server] Unknown protocol from {sock.getpeername()} ({data[:4]!r}) - closing")
            return None

        except (BlockingIOError, OSError):
            return "custom"
        except Exception as e:
            print(f"[server] Protocol detection error: {e}")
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
            auth_ok, client_meta = self._authenticate(client_sock, addr[0])
            if not auth_ok:
                return

            client_sock.settimeout(None)  # no timeout during active session

            # Phase 2: Active session loop
            print(f"[client {addr[0]}] Authenticated ({client_meta.get('username', 'anon')}, read_only={client_meta.get('read_only', False)}) — entering session")
            self._session_loop(client_sock, addr, client_meta)

        except proto.ProtocolError as e:
            print(f"[client {addr[0]}] Protocol error: {e}")
        except ConnectionResetError:
            pass
        except Exception as e:
            print(f"[client {addr[0]}] Unexpected error: {e}")
        finally:
            client_sock.close()

    def _authenticate(self, sock: socket.socket, client_ip: str = "") -> tuple[bool, dict]:
        """Run the auth handshake (supports dev password, Linux PAM, and invite tokens)."""
        meta = {"username": os.environ.get("USER", "wheel1"), "read_only": False}
        if not self.config.require_auth and not self.config.auth_password:
            ready, _, _ = select.select([sock], [], [], 0.15)
            if ready:
                decoded = self._recv_frame(sock)
                if decoded and decoded[0] == proto.FrameType.AUTH_RESPONSE and decoded[1].lstrip().startswith(b"{"):
                    creds = proto.decode_auth_credentials(decoded[1])
                    meta["console"] = bool(creds.get("console", False))
                    meta["session_name"] = creds.get("session_name", "")
            return True, meta

        if client_ip and self.rate_limiter.is_blocked(client_ip):
            try:
                sock.sendall(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"too many failed attempts"))
            except OSError:
                pass
            return False, meta

        try:
            sock.sendall(proto.encode_frame(
                proto.FrameType.AUTH_REQUEST,
                proto.encode_auth_request(self.session_mgr._next_session_id),
            ))

            decoded = self._recv_frame(sock)
            if not decoded:
                return False, meta
            ftype, payload = decoded
            if ftype != proto.FrameType.AUTH_RESPONSE:
                return False, meta

            # Support JSON PAM/invite credentials or legacy SHA-256 hash
            if payload.lstrip().startswith(b"{"):
                creds = proto.decode_auth_credentials(payload)
                invite_token = creds.get("invite_token", "")
                if invite_token:
                    rec = self.invites.redeem(invite_token)
                    if not rec:
                        sock.sendall(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"invalid or expired invite"))
                        return False, meta
                    meta["username"] = f"invite:{rec.created_by}"
                    meta["read_only"] = rec.read_only
                    sock.sendall(proto.encode_frame(proto.FrameType.AUTH_OK, b"\x01"))
                    return True, meta

                username = creds.get("username", "")
                password = creds.get("password", "")
                meta["username"] = username
                meta["read_only"] = bool(creds.get("read_only", False))

                if self.config.auth_password and password == self.config.auth_password:
                    sock.sendall(proto.encode_frame(proto.FrameType.AUTH_OK, b"\x01"))
                    return True, meta

                if authenticate_pam(username, password):
                    if client_ip:
                        self.rate_limiter.record_success(client_ip)
                    sock.sendall(proto.encode_frame(proto.FrameType.AUTH_OK, b"\x01"))
                    return True, meta

                if client_ip:
                    self.rate_limiter.record_failure(client_ip)
                sock.sendall(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"PAM authentication failed"))
                return False, meta

            if not self.config.auth_password:
                sock.sendall(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"password required"))
                return False, meta

            _, pw_hash = proto.decode_auth_response(payload)
            expected_hash = hashlib.sha256(self.config.auth_password.encode()).hexdigest().encode()
            if pw_hash != expected_hash:
                sock.sendall(proto.encode_frame(proto.FrameType.AUTH_FAIL, b"wrong password"))
                return False, meta

            sock.sendall(proto.encode_frame(proto.FrameType.AUTH_OK, b"\x01"))
            return True, meta

        except (struct.error, ConnectionError, proto.ProtocolError):
            return False, meta

    def _get_session_io(self, client_meta: dict, client_ip: str = ""):
        """Return (capture, input_fwd) for console or server-assigned workstation virtual session."""
        if client_meta.get("console", False):
            return self.capture, self.input_fwd

        sname = (client_meta.get("session_name") or "").strip()
        if not sname:
            # Server identifies the workstation by IP + user
            owner = client_meta.get("username", "wheel1")
            safe_ip = (client_ip or "local").replace(":", "_").replace(".", "-")
            sname = f"{owner}-{safe_ip}"

        if sname in ("console", "default"):
            return self.capture, self.input_fwd

        with self._virtual_lock:
            if sname in self._virtual_sessions:
                _, cap, inp = self._virtual_sessions[sname]
                return cap, inp

            print(f"[session] Starting headless GNOME session '{sname}'")
            owner = client_meta.get("username", "wheel1")
            self.broker.register(sname, owner=owner, display=sname, port=self.config.port, is_console=False)
            gnome = HeadlessGnomeSession(sname, width=1400, height=1050)
            dbus_addr = gnome.start()
            cap = MutterWaylandSession(dbus_addr=dbus_addr)
            cap.start()
            inp = InputForwarder(":0", wayland_session=cap)
            inp.connect()
            self._virtual_sessions[sname] = (gnome, cap, inp)
            return cap, inp

    def _session_loop(self, client_sock: socket.socket, addr, client_meta: dict | None = None):
        """Main loop during an active session — dedicated input thread + capture/send loop."""
        stop_event = threading.Event()
        meta = client_meta or {"username": "anon", "read_only": False}
        sess_capture, sess_input = self._get_session_io(meta, addr[0])

        def input_reader():
            recv_buf = bytearray()
            while self._running and not stop_event.is_set():
                chunk = self._recv_available(client_sock, 4096)
                if chunk is None:
                    stop_event.set()
                    return
                if chunk:
                    recv_buf.extend(chunk)
                    self._process_input_buffer(recv_buf, client_sock, meta, sess_input)

        input_thread = threading.Thread(target=input_reader, daemon=True)
        input_thread.start()

        last_frame_time = 0.0
        last_ping_time = time.monotonic()
        frame_interval = 1.0 / self.config.capture_fps
        prev_rgb: bytes | None = None
        prev_size: tuple[int, int] = (0, 0)

        try:
            while self._running and not stop_event.is_set():
                now = time.monotonic()
                if now - last_frame_time >= frame_interval and sess_capture:
                    frame = sess_capture.capture()
                    if frame is None and prev_rgb is None:
                        frame = getattr(sess_capture, "last_frame", None)
                    if frame:
                        if (frame.width, frame.height) != prev_size:
                            prev_rgb = None
                            prev_size = (frame.width, frame.height)
                        rects, tile_data = proto.compute_dirty_tiles(
                            prev_rgb, frame.data, frame.width, frame.height
                        )
                        prev_rgb = frame.data
                        last_frame_time = now
                        if rects:
                            encoded = proto.encode_screen_frame(
                                proto.ScreenFrame(
                                    width=frame.width, height=frame.height,
                                    bpp=24, dirty_rects=rects,
                                    image_data=tile_data,
                                ),
                                compressed=self.config.enable_compression,
                            )
                            try:
                                client_sock.sendall(proto.encode_frame(proto.FrameType.SCREEN_FRAME, encoded))
                            except ConnectionError:
                                break
                else:
                    time.sleep(0.005)

                if now - last_ping_time >= 15.0:
                    try:
                        client_sock.sendall(proto.encode_frame(proto.FrameType.PING, b""))
                        last_ping_time = now
                    except ConnectionError:
                        break
        finally:
            stop_event.set()
            input_thread.join(timeout=1.0)

    def _process_input_buffer(self, recv_buf: bytearray, sock: socket.socket, meta: dict, input_fwd=None):
        """Parse complete incoming frames from recv_buf and inject into display."""
        read_only = bool(meta.get("read_only", False))
        fwd = input_fwd or self.input_fwd
        while len(recv_buf) >= 10:
            result = proto.decode_frame(bytes(recv_buf))
            if not result:
                break

            ftype, payload = result
            del recv_buf[:10 + len(payload)]

            try:
                if ftype == proto.FrameType.MOUSE_MOVE and fwd and not read_only:
                    x, y = proto.decode_mouse_move(payload)
                    fwd.move_mouse(x, y)

                elif ftype == proto.FrameType.MOUSE_CLICK and fwd and not read_only:
                    x, y, button, pressed = proto.decode_mouse_click(payload)
                    if x > 0 or y > 0:
                        fwd.move_mouse(x, y)
                    fwd.mouse_button(MouseButton(button), pressed)

                elif ftype == proto.FrameType.KEY_DOWN and fwd and not read_only:
                    keycode, _ = proto.decode_key_event(payload)
                    fwd.key_down(keycode)

                elif ftype == proto.FrameType.KEY_UP and fwd and not read_only:
                    keycode, _ = proto.decode_key_event(payload)
                    fwd.key_up(keycode)

                elif ftype == proto.FrameType.CLIPBOARD_SET and not read_only:
                    self._set_remote_clipboard(proto.decode_clipboard(payload))

                elif ftype == proto.FrameType.CLIPBOARD_REQUEST:
                    text = self._get_remote_clipboard()
                    sock.sendall(proto.encode_frame(proto.FrameType.CLIPBOARD_SET, proto.encode_clipboard(text)))

                elif ftype == proto.FrameType.INVITE_CREATE and not read_only:
                    rec = self.invites.create_invite(
                        session_name=self.config.session.name,
                        created_by=meta.get("username", "wheel1"),
                        read_only=True,
                    )
                    sock.sendall(proto.encode_frame(proto.FrameType.INVITE_TOKEN, rec.token.encode("utf-8")))

                elif ftype == proto.FrameType.PING:
                    sock.sendall(proto.encode_frame(proto.FrameType.PONG, b"pong"))

            except Exception as e:
                print(f"[input] Error processing frame type {ftype}: {e}")

    def _set_remote_clipboard(self, text: str):
        """Set clipboard on the remote host (Wayland wl-copy or X11 xclip)."""
        import subprocess
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), timeout=1, check=True)
                return
            except (FileNotFoundError, subprocess.SubprocessError):
                continue

    def _get_remote_clipboard(self) -> str:
        """Read clipboard from the remote host (Wayland wl-paste or X11 xclip)."""
        import subprocess
        for cmd in (["wl-paste", "-n"], ["xclip", "-o", "-selection", "clipboard"]):
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=1, check=True)
                return res.stdout.decode("utf-8", errors="replace")
            except (FileNotFoundError, subprocess.SubprocessError):
                continue
        return ""

    # ── Socket helpers ───────────────────────────────────────────────────

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes | None:
        """Receive exactly N bytes from a socket."""
        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = sock.recv(n - len(buf))
                if not chunk:
                    return None
                buf.extend(chunk)
            except socket.timeout:
                return None
        return bytes(buf)

    def _recv_frame(self, sock: socket.socket) -> tuple[int, bytes] | None:
        """Receive a full protocol frame (10-byte header + payload)."""
        header = self._recv_exact(sock, 10)
        if not header:
            return None
        _, _, ftype, plen = struct.unpack("<4sBBI", header)
        payload = self._recv_exact(sock, plen) if plen > 0 else b""
        if payload is None:
            return None
        return proto.decode_frame(header + payload)

    def _recv_available(self, sock: socket.socket, max_n: int) -> bytes | None:
        """Receive available bytes; returns b'' on idle, None on disconnect/error."""
        ready, _, _ = select.select([sock], [], [], 0.01)
        if not ready:
            return b""
        try:
            data = sock.recv(max_n)
            return data if data else None
        except OSError:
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
