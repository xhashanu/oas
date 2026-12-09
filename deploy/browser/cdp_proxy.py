"""Internal CDP HTTP + WebSocket reverse proxy for oas-browser (:9222 -> 127.0.0.1:9223).

Rewrites incoming Host headers to 127.0.0.1:9223 (satisfying Chromium's strict Host check)
and rewrites webSocketDebuggerUrl hosts in /json/* responses back to the caller's Host header
so separate containers (oas-api, oas-worker) attach seamlessly over http://oas-browser:9222.
"""

from __future__ import annotations

import asyncio
import contextlib
import os

import httpx
import websockets

LISTEN_HOST = os.environ.get("OAS_CDP_PROXY_LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("OAS_CDP_PROXY_LISTEN_PORT", "9222"))
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = int(os.environ.get("OAS_CDP_UPSTREAM_PORT", "9223"))


async def _read_http_head(reader: asyncio.StreamReader) -> bytes:
    buf = bytearray()
    while len(buf) < 65536:
        chunk = await reader.read(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if b"\r\n\r\n" in buf:
            break
    return bytes(buf)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def _handle_client(
    client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
) -> None:
    up_writer: asyncio.StreamWriter | None = None
    try:
        head_raw = await asyncio.wait_for(_read_http_head(client_reader), timeout=10.0)
        if not head_raw or b"\r\n\r\n" not in head_raw:
            return
        head_bytes, leftover = head_raw.split(b"\r\n\r\n", 1)
        lines = head_bytes.decode("latin-1", errors="replace").split("\r\n")
        req_parts = lines[0].split(" ")
        if len(req_parts) < 3:
            return
        method, path, _ = req_parts[0].upper(), req_parts[1], req_parts[2]

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        caller_host = headers.get("host") or f"127.0.0.1:{LISTEN_PORT}"
        is_ws = headers.get("upgrade", "").lower() == "websocket"

        if is_ws:
            up_reader, up_writer = await asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT)
            rewritten_headers: list[str] = []
            for line in lines[1:]:
                low = line.lower()
                if low.startswith("host:"):
                    rewritten_headers.append(f"Host: {UPSTREAM_HOST}:{UPSTREAM_PORT}")
                elif low.startswith("origin:"):
                    continue
                elif line.strip():
                    rewritten_headers.append(line)
            outbound = (f"{lines[0]}\r\n" + "\r\n".join(rewritten_headers) + "\r\n\r\n").encode(
                "latin-1"
            )
            up_writer.write(outbound)
            if leftover:
                up_writer.write(leftover)
            await up_writer.drain()
            await asyncio.gather(
                _pipe(client_reader, up_writer),
                _pipe(up_reader, client_writer),
                return_exceptions=True,
            )
            return

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.request(
                method,
                f"http://{UPSTREAM_HOST}:{UPSTREAM_PORT}{path}",
                headers={"Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"},
            )
        body = resp.content
        if path.startswith("/json"):
            text = body.decode("utf-8", errors="replace").replace(
                f"{UPSTREAM_HOST}:{UPSTREAM_PORT}", caller_host
            )
            body = text.encode("utf-8")

        ctype = resp.headers.get("content-type", "application/json")
        client_writer.write(
            (
                f"HTTP/1.1 {resp.status_code} {resp.reason_phrase}\r\n"
                f"Content-Type: {ctype}\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            + body
        )
        await client_writer.drain()
    except Exception:
        pass
    finally:
        if up_writer is not None:
            with contextlib.suppress(Exception):
                up_writer.close()
        with contextlib.suppress(Exception):
            client_writer.close()


async def main() -> None:
    _ = websockets  # ensure dependency import check passes
    server = await asyncio.start_server(_handle_client, LISTEN_HOST, LISTEN_PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
