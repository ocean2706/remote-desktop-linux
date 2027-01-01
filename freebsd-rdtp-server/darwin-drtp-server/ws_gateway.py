#!/usr/bin/env python3
"""WebSocket-to-TCP gateway for browser clients (forwards binary RDP\\x03 frames).

Usage:
    ./ws_gateway.py --listen-port 3390 --target-host 127.0.0.1 --target-port 3389
"""

import argparse
import asyncio
import base64
import hashlib
import struct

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


async def _handle_ws_client(ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter,
                            target_host: str, target_port: int):
    try:
        raw_req = await ws_reader.readuntil(b"\r\n\r\n")
        headers = {}
        for line in raw_req.decode("latin1").split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        key = headers.get("sec-websocket-key")
        if not key:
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
            while True:
                data = await tcp_reader.read(65536)
                if not data:
                    break
                ws_writer.write(_encode_ws_frame(0x02, data))
                await ws_writer.drain()

        await asyncio.gather(ws_to_tcp(), tcp_to_ws(), return_exceptions=True)
        tcp_writer.close()
    except Exception:
        pass
    finally:
        ws_writer.close()


async def main():
    p = argparse.ArgumentParser(description="WebSocket gateway for Linux RDP")
    p.add_argument("--listen-host", default="127.0.0.1")
    p.add_argument("--listen-port", type=int, default=3390)
    p.add_argument("--target-host", default="127.0.0.1")
    p.add_argument("--target-port", type=int, default=3389)
    args = p.parse_args()

    srv = await asyncio.start_server(
        lambda r, w: _handle_ws_client(r, w, args.target_host, args.target_port),
        args.listen_host, args.listen_port,
    )
    print(f"[ws-gateway] Listening on ws://{args.listen_host}:{args.listen_port} -> {args.target_host}:{args.target_port}")
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
