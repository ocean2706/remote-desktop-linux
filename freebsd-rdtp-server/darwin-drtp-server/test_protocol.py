#!/usr/bin/env python3
"""Protocol-level tests — verify wire format without needing Xvfb/displays."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import protocol as proto


def test_frame_round_trip():
    """Verify a frame can be encoded and decoded back to the same type/payload."""
    payload = b"hello world" * 10
    encoded = proto.encode_frame(proto.FrameType.SCREEN_FRAME, payload)
    ftype, decoded = proto.decode_frame(encoded)

    assert ftype == proto.FrameType.SCREEN_FRAME, f"Wrong type: {ftype}"
    assert decoded == payload, f"Payload mismatch: {decoded[:20]}... vs {payload[:20]}..."
    print(f"[PASS] Frame encode/decode round-trip ({len(encoded)} bytes)")


def test_auth_handshake():
    """Verify auth request/response flow."""
    # Server sends AUTH_REQUEST
    req_payload = proto.encode_auth_request(session_id=42)
    assert len(req_payload) == 36, f"Expected 36-byte payload, got {len(req_payload)}"

    # Client reads it back
    encoded = proto.encode_frame(proto.FrameType.AUTH_REQUEST, req_payload)
    ftype, decoded = proto.decode_frame(encoded)
    sid, challenge = proto.decode_auth_response(decoded)

    assert ftype == proto.FrameType.AUTH_REQUEST
    assert sid == 42, f"Session ID mismatch: {sid}"
    assert len(challenge) == 32, f"Challenge should be 32 bytes, got {len(challenge)}"
    print(f"[PASS] Auth request/response ({sid}, challenge={challenge.hex()[:16]}...)")


def test_screen_frame_encoding():
    """Verify screen frame with dirty rects encodes/decodes correctly."""
    frame = proto.ScreenFrame(
        width=800, height=600, bpp=24,
        dirty_rects=[proto.DirtyRect(10, 20, 100, 50), proto.DirtyRect(300, 400, 200, 150)],
        image_data=b"\xff" * (800 * 600 * 3),  # simulated pixel data
    )

    encoded = proto.encode_screen_frame(frame)
    decoded = proto.decode_screen_frame(encoded)

    assert decoded.width == 800 and decoded.height == 600, "Dimensions mismatch"
    assert decoded.bpp == 24, "BPP mismatch"
    assert len(decoded.dirty_rects) == 2, f"Expected 2 rects, got {len(decoded.dirty_rects)}"
    assert decoded.dirty_rects[0].x == 10 and decoded.dirty_rects[0].y == 20
    assert decoded.dirty_rects[1].w == 200 and decoded.dirty_rects[1].h == 150
    print(f"[PASS] Screen frame with {len(decoded.dirty_rects)} dirty rects")


def test_input_events():
    """Verify mouse/keyboard event encoding."""
    # Mouse move
    encoded = proto.encode_mouse_move(100, 200)
    x, y = proto.decode_mouse_move(encoded)
    assert (x, y) == (100, 200), f"Mouse coords: ({x},{y})"

    # Mouse click
    encoded = proto.encode_mouse_click(50, 75, 1, True)
    x, y, button, pressed = proto.decode_mouse_click(encoded)
    assert (x, y, button, pressed) == (50, 75, 1, True), f"Click: {x,y},{button},{pressed}"

    # Key event
    encoded = proto.encode_key_event(42, False)
    kc, released = proto.decode_key_event(encoded)
    assert (kc, released) == (42, False), f"Key: {kc}, released={released}"

    print(f"[PASS] Input events (mouse move/click, key up/down)")


def test_incomplete_frame_handling():
    """Verify we don't crash on truncated frames."""
    # A valid frame header but no payload
    bad = b"\x52\x44\x54\x03\x00\x0A\x00\x00\x00\xF0"  # says 240 bytes follow, but none here
    result = proto.decode_frame(bad)
    assert result is None, "Should return None for incomplete frame"

    # Empty data
    assert proto.decode_frame(b"") is None
    assert proto.decode_frame(b"\x52\x44") is None  # too short
    print(f"[PASS] Incomplete/truncated frame handling (returns None)")


def test_ping_pong():
    """Verify keepalive round-trip."""
    ping = proto.encode_frame(proto.FrameType.PING, b"")
    pong = proto.encode_frame(proto.FrameType.PONG, b"pong")

    ftype1, _ = proto.decode_frame(ping)
    ftype2, payload2 = proto.decode_frame(pong)

    assert ftype1 == proto.FrameType.PING
    assert ftype2 == proto.FrameType.PONG and payload2 == b"pong"
    print(f"[PASS] Ping/pong keepalive")


def test_clipboard_and_auth_credentials():
    """Verify clipboard and PAM/invite auth credential encoding."""
    clip = proto.encode_clipboard("hello clipboard 🚀")
    assert proto.decode_clipboard(clip) == "hello clipboard 🚀"

    creds = proto.encode_auth_credentials("wheel1", "secret", session_name="dev", read_only=True, invite_token="inv-123")
    decoded = proto.decode_auth_credentials(creds)
    assert decoded["username"] == "wheel1"
    assert decoded["read_only"] is True
    assert decoded["invite_token"] == "inv-123"
    print("[PASS] Clipboard & auth credentials round-trip")


def test_dirty_tile_diff_and_patch():
    """Verify dirty-tile diffing skips identical frames and patches changed tiles."""
    w, h = 128, 128
    prev = bytearray(w * h * 3)
    curr = bytearray(prev)
    rects0, data0 = proto.compute_dirty_tiles(bytes(prev), bytes(curr), w, h, tile_size=64)
    assert rects0 == [] and data0 == b""

    # Modify one pixel in tile (64, 64)
    curr[(70 * w + 70) * 3] = 0xAB
    rects1, data1 = proto.compute_dirty_tiles(bytes(prev), bytes(curr), w, h, tile_size=64)
    assert len(rects1) == 1 and (rects1[0].x, rects1[0].y) == (64, 64)

    fb = bytearray(prev)
    proto.apply_dirty_tiles(fb, w, h, rects1, data1)
    assert fb == curr
    print("[PASS] Dirty-tile diff & patch")


def main():
    tests = [test_frame_round_trip, test_auth_handshake, test_screen_frame_encoding,
             test_input_events, test_incomplete_frame_handling, test_ping_pong,
             test_clipboard_and_auth_credentials, test_dirty_tile_diff_and_patch]

    print("=" * 60)
    print("Protocol unit tests")
    print("=" * 60)

    passed = failed = 0
    for t in tests:
        try:
            t()
            passed += 1
        except AssertionError as e:
            print(f"[FAIL] {t.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"[ERROR] {t.__name__}: {type(e).__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
