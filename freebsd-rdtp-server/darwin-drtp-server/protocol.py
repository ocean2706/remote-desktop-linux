"""Wire protocol for Linux RDP Server ↔ Client communication.

Binary frame format (all integers little-endian unless noted):

┌──────────────┬───────────┬──────────────┬──────────────────┐
│ magic (4B)   │ version   │ type (1B)    │ payload length   │
│ 0x52 0x44 0x50 0x03 = "RDP" + v3       │ (4B LE)          │
├──────────────┴───────────┴──────────────┴──────────────────┤
│ payload                                                    │
└────────────────────────────────────────────────────────────┘

Frame types:
  0x01 AUTH_REQUEST    — server sends auth challenge
  0x02 AUTH_RESPONSE   — client sends password hash
  0x03 AUTH_OK         — server accepts
  0x04 AUTH_FAIL       — server rejects
  0x05 SCREEN_FRAME    — screen update (compressed image + metadata)
  0x06 MOUSE_MOVE      — mouse position change
  0x07 MOUSE_CLICK     — button press/release
  0x08 KEY_DOWN        — key pressed
  0x09 KEY_UP          — key released
  0x0A RESIZE_REQUEST  — client asks to resize display
  0x0B RESIZE_ACK      — server confirms new size
  0x0C PING            — keepalive ping
  0x0D PONG            — keepalive pong

Compression: payloads use LZ4 when negotiated, raw otherwise.
Screen frames include a dirty-rect list for partial updates (Windows RDP style).
"""

import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional


MAGIC = b"\x52\x44\x54\x03"  # "RDT" + version byte (RDTP)


class FrameType(IntEnum):
    AUTH_REQUEST = 0x01
    AUTH_RESPONSE = 0x02
    AUTH_OK = 0x03
    AUTH_FAIL = 0x04
    SCREEN_FRAME = 0x05
    MOUSE_MOVE = 0x06
    MOUSE_CLICK = 0x07
    KEY_DOWN = 0x08
    KEY_UP = 0x09
    RESIZE_REQUEST = 0x0A
    RESIZE_ACK = 0x0B
    PING = 0x0C
    PONG = 0x0D
    CLIPBOARD_SET = 0x0E
    CLIPBOARD_REQUEST = 0x0F
    INVITE_CREATE = 0x10
    INVITE_TOKEN = 0x11
    AUDIO_DATA = 0x12
    FILE_OFFER = 0x13
    FILE_CHUNK = 0x14
    SESSION_LIST = 0x15


# ── Frame encoding/decoding ─────────────────────────────────────────────────

class ProtocolError(Exception):
    """Invalid or malformed protocol message."""


def encode_frame(frame_type: int, payload: bytes) -> bytes:
    """Encode a frame into its wire format."""
    header = struct.pack("<4sBBI", MAGIC, 3, frame_type, len(payload))
    return header + payload


def decode_frame(data: bytes):
    """Decode one frame from raw bytes. Returns (frame_type, payload) or None if incomplete."""
    if len(data) < 10:
        return None

    magic, version, ftype, plen = struct.unpack("<4sBBI", data[:10])
    # Strip version byte from magic check — we only care about the "RDT" prefix
    if magic[:3] != b"\x52\x44\x54":  # not starting with RDT
        raise ProtocolError(f"Bad magic: {magic!r}")

    if len(data) < 10 + plen:
        return None  # incomplete frame, need more data

    payload = data[10:10 + plen]
    return ftype, payload


# ── Auth protocol ───────────────────────────────────────────────────────────

def encode_auth_request(session_id: int) -> bytes:
    """Build AUTH_REQUEST payload."""
    import os
    challenge = os.urandom(32)
    return struct.pack("<I", session_id) + challenge


def decode_auth_response(payload: bytes) -> tuple[int, bytes]:
    """Extract session_id and password from AUTH_RESPONSE."""
    if len(payload) < 36:
        raise ProtocolError("AUTH_RESPONSE too short")
    sid, = struct.unpack("<I", payload[:4])
    pw = payload[4:]
    return sid, pw


# ── Screen frame format ─────────────────────────────────────────────────────

@dataclass
class DirtyRect:
    """A rectangular region of the screen that changed."""
    x: int
    y: int
    w: int
    h: int


@dataclass
class ScreenFrame:
    """A complete screen update frame."""
    width: int
    height: int
    bpp: int                   # bits per pixel (24 or 32)
    dirty_rects: list[DirtyRect]
    image_data: bytes          # Raw pixel data for all dirty rects concatenated


def encode_screen_frame(frame: ScreenFrame, compressed: bool = True) -> bytes:
    """Encode a screen frame for transmission."""
    # Header: width(2B) + height(2B) + bpp(1B) + reserved(1B) + num_rects(2B)
    header = struct.pack("<HHBBH",
                         frame.width, frame.height, frame.bpp, 0, len(frame.dirty_rects))

    # Dirty rect list
    rects_payload = b""
    for r in frame.dirty_rects:
        rects_payload += struct.pack("<HHHH", r.x, r.y, r.w, r.h)

    combined = header + rects_payload + frame.image_data

    if compressed:
        import zlib
        return b"\x02" + zlib.compress(combined, level=1)

    return combined


def decode_screen_frame(raw: bytes):
    """Decode a screen frame from received bytes."""
    idx = 0

    # Check compression flag:
    # 0x01 + LZ4 frame magic (04 22 4d 18) -> LZ4
    # 0x02 + valid zlib header -> zlib
    if len(raw) >= 5 and raw[0] == 0x01 and raw[1:5] == b"\x04\x22\x4d\x18":
        try:
            import lz4.frame
            raw = lz4.frame.decompress(raw[1:])
            idx = 0
        except ImportError as exc:
            raise ProtocolError("Received LZ4-compressed frame, but 'lz4' package is not installed") from exc
        except Exception as exc:
            raise ProtocolError(f"Failed to decompress LZ4 screen frame: {exc}") from exc
    elif len(raw) >= 3 and raw[0] == 0x02 and (raw[1] & 0x0F) == 8 and ((raw[1] << 8) | raw[2]) % 31 == 0:
        try:
            import zlib
            raw = zlib.decompress(raw[1:])
            idx = 0
        except Exception as exc:
            raise ProtocolError(f"Failed to decompress zlib screen frame: {exc}") from exc

    if len(raw) < idx + 8:
        raise ProtocolError("Screen frame header too short")

    # Parse 8-byte header: width(2B) + height(2B) + bpp(1B) + reserved(1B) + num_rects(2B)
    w, h, bpp, _, num_rects = struct.unpack("<HHBBH", raw[idx:idx + 8])
    idx += 8

    dirty_rects = []
    for _ in range(num_rects):
        x, y, rw, rh = struct.unpack("<HHHH", raw[idx:idx + 8])
        dirty_rects.append(DirtyRect(x=x, y=y, w=rw, h=rh))
        idx += 8

    image_data = raw[idx:]
    return ScreenFrame(width=w, height=h, bpp=bpp, dirty_rects=dirty_rects, image_data=image_data)


# ── Input event encoding ────────────────────────────────────────────────────

def encode_mouse_move(x: int, y: int) -> bytes:
    return struct.pack("<HH", x, y)


def encode_mouse_click(x: int, y: int, button: int, pressed: bool) -> bytes:
    return struct.pack("<HHB?", x, y, button, pressed)


def encode_key_event(keycode: int, pressed: bool) -> bytes:
    return struct.pack("<H?", keycode, pressed)


def decode_mouse_move(payload: bytes):
    if len(payload) < 4:
        raise ProtocolError("MOUSE_MOVE payload too short")
    x, y = struct.unpack("<HH", payload[:4])
    return x, y


def decode_mouse_click(payload: bytes):
    if len(payload) < 6:
        raise ProtocolError("MOUSE_CLICK payload too short")
    x, y, button, pressed = struct.unpack("<HHB?", payload[:6])
    return x, y, button, pressed


def compute_dirty_tiles(prev_rgb: bytes | None, curr_rgb: bytes,
                        width: int, height: int, tile_size: int = 64) -> tuple[list[DirtyRect], bytes]:
    """Compare curr_rgb against prev_rgb in tile_size x tile_size blocks.

    Returns (dirty_rects, concatenated_tile_rgb). Empty list means no change.
    """
    expected = width * height * 3
    if prev_rgb is None or len(prev_rgb) != expected or len(curr_rgb) != expected:
        return [DirtyRect(0, 0, width, height)], curr_rgb

    if prev_rgb == curr_rgb:
        return [], b""

    rects: list[DirtyRect] = []
    chunks: list[bytes] = []
    stride = width * 3
    prev_mv = memoryview(prev_rgb)
    curr_mv = memoryview(curr_rgb)

    for ty in range(0, height, tile_size):
        th = min(tile_size, height - ty)
        for tx in range(0, width, tile_size):
            tw = min(tile_size, width - tx)
            row_len = tw * 3
            changed = False
            tile_buf = bytearray(row_len * th)
            for row in range(th):
                off = (ty + row) * stride + tx * 3
                curr_slice = curr_mv[off:off + row_len]
                if not changed and curr_slice != prev_mv[off:off + row_len]:
                    changed = True
                tile_buf[row * row_len:(row + 1) * row_len] = curr_slice
            if changed:
                rects.append(DirtyRect(tx, ty, tw, th))
                chunks.append(bytes(tile_buf))

    return rects, b"".join(chunks)


def apply_dirty_tiles(framebuffer: bytearray, width: int, height: int,
                      dirty_rects: list[DirtyRect], image_data: bytes) -> None:
    """Patch dirty_rects pixel data into an existing RGB24 framebuffer in-place."""
    if len(dirty_rects) == 1 and dirty_rects[0].x == 0 and dirty_rects[0].y == 0 \
            and dirty_rects[0].w == width and dirty_rects[0].h == height:
        framebuffer[:] = image_data[:width * height * 3]
        return

    stride = width * 3
    idx = 0
    for r in dirty_rects:
        row_len = r.w * 3
        for row in range(r.h):
            dst_off = (r.y + row) * stride + r.x * 3
            framebuffer[dst_off:dst_off + row_len] = image_data[idx:idx + row_len]
            idx += row_len


def decode_key_event(payload: bytes):
    if len(payload) < 3:
        raise ProtocolError("KEY event payload too short")
    keycode, pressed = struct.unpack("<H?", payload[:3])
    return keycode, pressed


# ── Clipboard & Invite encoding ─────────────────────────────────────────────

def encode_clipboard(text: str) -> bytes:
    """Encode UTF-8 clipboard text."""
    return text.encode("utf-8", errors="replace")


def decode_clipboard(payload: bytes) -> str:
    """Decode UTF-8 clipboard text."""
    return payload.decode("utf-8", errors="replace")


def encode_auth_credentials(username: str, password: str, session_name: str = "",
                            read_only: bool = False, invite_token: str = "") -> bytes:
    """Encode JSON-based PAM/invite auth payload."""
    import json
    return json.dumps({
        "username": username,
        "password": password,
        "session_name": session_name,
        "read_only": read_only,
        "invite_token": invite_token,
    }).encode("utf-8")


def decode_auth_credentials(payload: bytes) -> dict:
    """Decode JSON-based PAM/invite auth payload."""
    import json
    try:
        data = json.loads(payload.decode("utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    raise ProtocolError("Invalid AUTH_RESPONSE credentials payload")
