#!/usr/bin/env python3
"""WebSocket-to-TCP gateway for RDTP (binary & molcajete6072 Guacamole bridge)."""

import argparse
import asyncio
import base64
import hashlib
import io
import json
import struct
import time
from pathlib import Path

import protocol as proto

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def _read_ws_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        hdr = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b""
    payload = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            payload[i] ^= mask[i % 4]
    return opcode, bytes(payload)


def _encode_ws_frame(opcode: int, payload: bytes) -> bytes:
    n = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


def encode_guac_instruction(*args: str) -> str:
    return ",".join(f"{len(a)}.{a}" for a in args) + ";"


def decode_guac_instructions(buf: str) -> tuple[list[list[str]], str]:
    instructions: list[list[str]] = []
    idx = 0
    n = len(buf)
    while idx < n:
        cur = idx
        elements: list[str] = []
        complete = False
        while cur < n:
            dot = buf.find(".", cur)
            if dot == -1:
                break
            length_str = buf[cur:dot]
            if not length_str.isdigit():
                break
            elen = int(length_str)
            start = dot + 1
            end = start + elen
            if end >= n:
                break
            elements.append(buf[start:end])
            sep = buf[end]
            cur = end + 1
            if sep == ";":
                complete = True
                break
            if sep != ",":
                break
        if not complete:
            break
        instructions.append(elements)
        idx = cur
    return instructions, buf[idx:]


async def _open_backend(target_host: str, target_port: int, unix_socket: str | None = None):
    if unix_socket and target_port == 3389 and Path(unix_socket).exists():
        return await asyncio.open_unix_connection(unix_socket)
    return await asyncio.open_connection(target_host, target_port)


async def _bridge_binary_rdtp(ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter,
                              target_host: str, target_port: int, codec: str = "jpeg",
                              unix_socket: str | None = None):
    """Binary WebSocket bridge (Option 1: raw JPEG/PNG + createImageBitmap, Option 2: H.264 NALs).

    Binary packet format: <HHB (x:u16, y:u16, mime:u8 [0=jpeg,1=png,2=h264]) + payload
    """
    from PIL import Image

    tcp_reader, tcp_writer = await _open_backend(target_host, target_port, unix_socket)
    tcp_writer.write(proto.encode_frame(
        proto.FrameType.AUTH_RESPONSE,
        json.dumps({"console": True}).encode("utf-8"),
    ))
    await tcp_writer.drain()

    async def ws_to_rdtp():
        while True:
            frame = await _read_ws_frame(ws_reader)
            if frame is None:
                break
            opcode, data = frame
            if opcode == 0x08:
                break
            if opcode == 0x09:
                ws_writer.write(_encode_ws_frame(0x0A, data))
                await ws_writer.drain()
            elif opcode in (0x01, 0x02):
                tcp_writer.write(data)
                await tcp_writer.drain()

    async def rdtp_to_ws():
        fb: Image.Image | None = None
        while True:
            try:
                hdr = await tcp_reader.readexactly(10)
                _, _, ftype, plen = struct.unpack("<4sBBI", hdr)
                payload = await tcp_reader.readexactly(plen) if plen > 0 else b""
            except asyncio.IncompleteReadError:
                break
            if ftype == proto.FrameType.SCREEN_FRAME:
                sf = proto.decode_screen_frame(payload)
                if fb is None or fb.size != (sf.width, sf.height):
                    fb = Image.new("RGB", (sf.width, sf.height))
                idx = 0
                min_x, min_y, max_x, max_y = sf.width, sf.height, 0, 0
                for r in sf.dirty_rects:
                    row_bytes = r.w * 3 * r.h
                    fb.paste(Image.frombytes("RGB", (r.w, r.h), sf.image_data[idx:idx + row_bytes]), (r.x, r.y))
                    idx += row_bytes
                    min_x, min_y = min(min_x, r.x), min(min_y, r.y)
                    max_x, max_y = max(max_x, r.x + r.w), max(max_y, r.y + r.h)
                if max_x > min_x and max_y > min_y:
                    region = fb.crop((min_x, min_y, max_x, max_y))
                    bio = io.BytesIO()
                    if (max_x - min_x) * (max_y - min_y) > 64 * 64:
                        mime_id = 0
                        region.save(bio, format="JPEG", quality=60)
                    else:
                        mime_id = 1
                        region.save(bio, format="PNG", compress_level=6)
                    pkt = struct.pack("<HHB", min_x, min_y, mime_id) + bio.getvalue()
                    ws_writer.write(_encode_ws_frame(0x02, pkt))
                    await ws_writer.drain()
            elif ftype == proto.FrameType.PING:
                tcp_writer.write(proto.encode_frame(proto.FrameType.PONG, b"pong"))
                await tcp_writer.drain()

    await asyncio.gather(ws_to_rdtp(), rdtp_to_ws(), return_exceptions=True)
    tcp_writer.close()


async def _bridge_terminal_ws(ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter,
                              target_host: str, target_port: int,
                              audit_log: str = "/tmp/molcajete-terminal-audit.jsonl"):
    """Lightweight text-only WebSocket bridge for SSH/terminal with structured audit logging."""
    import pty, os, fcntl, termios, struct as _st

    def log_event(direction: str, data: bytes):
        try:
            with open(audit_log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.time(), "dir": direction, "text": data.decode("utf-8", errors="replace")}) + "\n")
        except OSError:
            pass

    if target_port in (3389, 4489):
        master_fd, slave_fd = pty.openpty()
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, _st.pack("HHHH", 32, 120, 0, 0))
        proc = await asyncio.create_subprocess_exec(
            "/bin/bash", "-i",
            stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
            start_new_session=True,
        )
        os.close(slave_fd)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[bytes] = asyncio.Queue()

        def on_pty_read():
            try:
                data = os.read(master_fd, 4096)
                if data:
                    q.put_nowait(data)
                else:
                    q.put_nowait(b"")
            except OSError:
                q.put_nowait(b"")

        loop.add_reader(master_fd, on_pty_read)

        async def ws_to_pty():
            while True:
                frame = await _read_ws_frame(ws_reader)
                if frame is None or frame[0] == 0x08:
                    break
                if frame[0] in (0x01, 0x02):
                    log_event("in", frame[1])
                    os.write(master_fd, frame[1])

        async def pty_to_ws():
            while True:
                data = await q.get()
                if not data:
                    break
                log_event("out", data)
                ws_writer.write(_encode_ws_frame(0x01, data))
                await ws_writer.drain()

        try:
            await asyncio.gather(ws_to_pty(), pty_to_ws(), return_exceptions=True)
        finally:
            loop.remove_reader(master_fd)
            os.close(master_fd)
            if proc.returncode is None:
                proc.terminate()
        return

    tcp_reader, tcp_writer = await asyncio.open_connection(target_host, target_port)

    async def ws_to_tcp():
        while True:
            frame = await _read_ws_frame(ws_reader)
            if frame is None or frame[0] == 0x08:
                break
            if frame[0] in (0x01, 0x02):
                log_event("in", frame[1])
                tcp_writer.write(frame[1])
                await tcp_writer.drain()

    async def tcp_to_ws():
        while True:
            data = await tcp_reader.read(4096)
            if not data:
                break
            log_event("out", data)
            ws_writer.write(_encode_ws_frame(0x01, data))
            await ws_writer.drain()

    await asyncio.gather(ws_to_tcp(), tcp_to_ws(), return_exceptions=True)
    tcp_writer.close()


async def _bridge_molcajete_rdtp(ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter,
                                 target_host: str, target_port: int):
    """Translate Guacamole/molcajete6072 text instructions <-> RDTP binary frames."""
    from PIL import Image

    async def send_guac(*args: str):
        ws_writer.write(_encode_ws_frame(0x01, encode_guac_instruction(*args).encode("utf-8")))
        await ws_writer.drain()

    tcp_reader, tcp_writer = await asyncio.open_connection(target_host, target_port)
    tcp_writer.write(proto.encode_frame(
        proto.FrameType.AUTH_RESPONSE,
        json.dumps({"console": True}).encode("utf-8"),
    ))
    await tcp_writer.drain()

    await send_guac("ready", "rdtp-web")

    async def ws_to_rdtp():
        text_buf = ""
        prev_mask = 0
        while True:
            frame = await _read_ws_frame(ws_reader)
            if frame is None:
                break
            opcode, data = frame
            if opcode == 0x08:
                break
            if opcode == 0x09:
                ws_writer.write(_encode_ws_frame(0x0A, data))
                await ws_writer.drain()
                continue
            if opcode not in (0x01, 0x02):
                continue
            text_buf += data.decode("utf-8", errors="replace")
            insts, text_buf = decode_guac_instructions(text_buf)
            for inst in insts:
                if not inst:
                    continue
                op = inst[0]
                if op == "mouse" and len(inst) >= 4:
                    x, y, mask = int(float(inst[1])), int(float(inst[2])), int(inst[3])
                    tcp_writer.write(proto.encode_frame(proto.FrameType.MOUSE_MOVE, proto.encode_mouse_move(x, y)))
                    for bit, btn in ((1, 1), (2, 2), (4, 3)):
                        if (mask & bit) != (prev_mask & bit):
                            pressed = bool(mask & bit)
                            tcp_writer.write(proto.encode_frame(
                                proto.FrameType.MOUSE_CLICK, proto.encode_mouse_click(x, y, btn, pressed)
                            ))
                    prev_mask = mask
                    await tcp_writer.drain()
                elif op == "key" and len(inst) >= 3:
                    ks, pressed = int(inst[1]) & 0xFFFF, inst[2] == "1"
                    ft = proto.FrameType.KEY_DOWN if pressed else proto.FrameType.KEY_UP
                    tcp_writer.write(proto.encode_frame(ft, proto.encode_key_event(ks, pressed)))
                    await tcp_writer.drain()

    async def rdtp_to_ws():
        sent_size = False
        fb: Image.Image | None = None
        while True:
            try:
                hdr = await tcp_reader.readexactly(10)
                _, _, ftype, plen = struct.unpack("<4sBBI", hdr)
                payload = await tcp_reader.readexactly(plen) if plen > 0 else b""
            except asyncio.IncompleteReadError:
                break
            if ftype == proto.FrameType.SCREEN_FRAME:
                sf = proto.decode_screen_frame(payload)
                if not sent_size:
                    await send_guac("size", "0", str(sf.width), str(sf.height))
                    sent_size = True
                if fb is None or fb.size != (sf.width, sf.height):
                    fb = Image.new("RGB", (sf.width, sf.height))

                idx = 0
                min_x, min_y, max_x, max_y = sf.width, sf.height, 0, 0
                for r in sf.dirty_rects:
                    row_bytes = r.w * 3 * r.h
                    tile_rgb = sf.image_data[idx:idx + row_bytes]
                    idx += row_bytes
                    fb.paste(Image.frombytes("RGB", (r.w, r.h), tile_rgb), (r.x, r.y))
                    if r.x < min_x: min_x = r.x
                    if r.y < min_y: min_y = r.y
                    if r.x + r.w > max_x: max_x = r.x + r.w
                    if r.y + r.h > max_y: max_y = r.y + r.h

                batch: list[bytes] = []
                if max_x > min_x and max_y > min_y:
                    region = fb.crop((min_x, min_y, max_x, max_y))
                    bio = io.BytesIO()
                    if (max_x - min_x) * (max_y - min_y) > 64 * 64:
                        mime = "image/jpeg"
                        region.save(bio, format="JPEG", quality=60)
                    else:
                        mime = "image/png"
                        region.save(bio, format="PNG", compress_level=6)
                    b64 = base64.b64encode(bio.getvalue()).decode("ascii")
                    batch.append(_encode_ws_frame(0x01, encode_guac_instruction("img", "0", "12", "0", mime, str(min_x), str(min_y)).encode("utf-8")))
                    batch.append(_encode_ws_frame(0x01, encode_guac_instruction("blob", "0", b64).encode("utf-8")))
                    batch.append(_encode_ws_frame(0x01, encode_guac_instruction("end", "0").encode("utf-8")))
                batch.append(_encode_ws_frame(0x01, encode_guac_instruction("sync", str(int(time.time() * 1000))).encode("utf-8")))
                ws_writer.write(b"".join(batch))
                await ws_writer.drain()
            elif ftype == proto.FrameType.PING:
                tcp_writer.write(proto.encode_frame(proto.FrameType.PONG, b"pong"))
                await tcp_writer.drain()

    await asyncio.gather(ws_to_rdtp(), rdtp_to_ws(), return_exceptions=True)
    tcp_writer.close()


async def _handle_ws_client(ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter,
                            target_host: str, target_port: int, web_root: str | None = None,
                            molcajete: bool = False, unix_socket: str | None = None,
                            require_pam: bool = False):
    try:
        raw_req = await ws_reader.readuntil(b"\r\n\r\n")
        req_lines = raw_req.decode("latin1").split("\r\n")
        req_line = req_lines[0].split(" ") if req_lines else []
        req_path = req_line[1].split("?")[0] if len(req_line) >= 2 else "/"
        headers = {}
        for line in req_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        key = headers.get("sec-websocket-key")
        if not key:
            if web_root:
                import mimetypes
                rel = "index.html" if req_path == "/" else req_path.lstrip("/")
                fpath = (Path(web_root) / rel).resolve()
                if str(fpath).startswith(str(Path(web_root).resolve())) and fpath.is_file():
                    body = fpath.read_bytes()
                    ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                    hdr = f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                    ws_writer.write(hdr.encode("ascii") + body)
                else:
                    ws_writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\nConnection: close\r\n\r\nNot Found")
                await ws_writer.drain()
            ws_writer.close()
            return

        accept = base64.b64encode(hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()).decode("ascii")
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        ws_writer.write(resp.encode("ascii"))
        await ws_writer.drain()

        if require_pam:
            from auth_pam import authenticate_pam
            auth_hdr = headers.get("authorization", "")
            ok = False
            if auth_hdr.lower().startswith("basic "):
                try:
                    user_pw = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8")
                    u, pw = user_pw.split(":", 1)
                    ok = authenticate_pam(u, pw)
                except Exception:
                    ok = False
            if not ok:
                ws_writer.write(b"HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Basic realm=\"molcajete\"\r\nContent-Length: 12\r\n\r\nUnauthorized")
                await ws_writer.drain()
                ws_writer.close()
                return

        if req_path == "/ws-terminal":
            await _bridge_terminal_ws(ws_reader, ws_writer, target_host, target_port)
            return

        if req_path == "/ws-rdtp":
            await _bridge_binary_rdtp(ws_reader, ws_writer, target_host, target_port, unix_socket=unix_socket)
            return

        if molcajete and target_port == 3389:
            await _bridge_molcajete_rdtp(ws_reader, ws_writer, target_host, target_port)
            return

        tcp_reader, tcp_writer = await asyncio.open_connection(target_host, target_port)

        async def ws_to_tcp():
            while True:
                frame = await _read_ws_frame(ws_reader)
                if frame is None:
                    break
                opcode, data = frame
                if opcode == 0x08:
                    break
                if opcode in (0x01, 0x02):
                    tcp_writer.write(data)
                    await tcp_writer.drain()
                elif opcode == 0x09:
                    ws_writer.write(_encode_ws_frame(0x0A, data))
                    await ws_writer.drain()

        async def tcp_to_ws():
            out_opcode = 0x01 if molcajete else 0x02
            while True:
                data = await tcp_reader.read(65536)
                if not data:
                    break
                ws_writer.write(_encode_ws_frame(out_opcode, data))
                await ws_writer.drain()

        await asyncio.gather(ws_to_tcp(), tcp_to_ws(), return_exceptions=True)
        tcp_writer.close()
    except Exception:
        pass
    finally:
        ws_writer.close()


async def main():
    p = argparse.ArgumentParser(description="WebSocket gateway for RDTP (binary & molcajete6072)")
    p.add_argument("--listen-host", default="127.0.0.1")
    p.add_argument("--listen-port", type=int, default=3390)
    p.add_argument("--target-host", default="127.0.0.1")
    p.add_argument("--target-port", type=int, default=3389)
    p.add_argument("--molcajete", action="store_true", default=False)
    p.add_argument("--web-root", default=None)
    p.add_argument("--unix-socket", default="/tmp/rdtp-server.sock", help="Co-located RDTP Unix socket fast path")
    p.add_argument("--require-pam-auth", action="store_true", default=False, help="Enable PAM Basic auth gate")
    args = p.parse_args()

    srv = await asyncio.start_server(
        lambda r, w: _handle_ws_client(
            r, w, args.target_host, args.target_port, args.web_root,
            args.molcajete, args.unix_socket, args.require_pam_auth,
        ),
        args.listen_host, args.listen_port,
    )
    print(f"[ws-gateway] Listening on ws://{args.listen_host}:{args.listen_port} -> {args.target_host}:{args.target_port}")
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
