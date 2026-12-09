"""Standalone fail-closed HTTP CONNECT & plain-HTTP proxy relay with hot-reload control.

This module intentionally has zero internal ``oas.*`` imports so it can run both
in-process inside OAS (local Windows dev) and standalone inside ``deploy/browser/Dockerfile``
as ``/app/browser_proxy_relay.py``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import ipaddress
import json
import os
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from python_socks.async_.asyncio import Proxy as SocksProxy

ProxyProtocol = Literal["http", "https", "socks5", "socks5h"]

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "host.docker.internal",
        "gateway.docker.internal",
        "oas-api",
        "oas-browser",
        "oas-mcp",
        "oas-worker",
        "oas-scheduler",
        "oas-telegram",
        "redis",
        "metadata.google.internal",
    }
)
_BLOCKED_METADATA_IPS = frozenset({"169.254.169.254", "fd00:ec2::254", "100.100.100.200"})


def _is_ip_unsafe(raw_ip: str) -> bool:
    addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    if str(addr) in _BLOCKED_METADATA_IPS:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def is_destination_blocked(host: str) -> bool:
    """Return True if destination host is loopback, RFC1918, metadata, or internal Docker DNS."""
    clean = host.strip().strip("[]").rstrip(".").lower()
    if not clean:
        return True
    if clean in _BLOCKED_HOSTNAMES or clean.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        ipaddress.ip_address(clean)
        return _is_ip_unsafe(clean)
    except ValueError:
        return False


async def resolve_safe_destination_ip(host: str, port: int) -> str:
    """Resolve destination hostname for Direct mode and verify every returned IP is public."""
    if is_destination_blocked(host):
        raise PermissionError(f"Blocked unsafe destination host: {host}")

    clean = host.strip().strip("[]")
    try:
        ip_obj = ipaddress.ip_address(clean)
        if _is_ip_unsafe(str(ip_obj)):
            raise PermissionError(f"Blocked unsafe IP destination: {host}")
        return str(ip_obj)
    except ValueError:
        pass

    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(
        clean,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
    )
    for _family, _type, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if _is_ip_unsafe(ip_str):
            raise PermissionError(f"Destination '{host}' resolved to unsafe IP '{ip_str}'")
    if not infos:
        raise OSError(f"No DNS records for destination '{host}'")
    return str(infos[0][4][0])


@dataclass
class ProxyUpstreamConfig:
    """Hot-swappable upstream proxy configuration held in memory by BrowserProxyRelay."""

    enabled: bool = False
    fail_closed: bool = True
    label: str = "Direct"
    protocol: ProxyProtocol = "http"
    host: str = ""
    port: int = 8080
    username: str | None = None
    password: str | None = None
    bypass_hosts: list[str] = field(default_factory=list)

    def should_bypass(self, host: str) -> bool:
        clean = host.strip().strip("[]").rstrip(".").lower()
        for entry in self.bypass_hosts:
            pat = entry.strip().lower().removeprefix("*.")
            if not pat:
                continue
            if clean == pat or clean.endswith(f".{pat}"):
                return True
        return False

    def to_httpx_proxy_url(self) -> str | None:
        if not self.enabled or not self.host.strip():
            return None
        scheme = self.protocol
        auth = ""
        if self.username is not None and self.username != "":
            u = quote(self.username, safe="")
            p = quote(self.password or "", safe="")
            auth = f"{u}:{p}@"
        host_part = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"{scheme}://{auth}{host_part}:{self.port}"

    def to_socks_url(self) -> str:
        """Build a python-socks compatible ``socks5://`` URL (remote DNS enabled via ``rdns=True``)."""
        auth = ""
        if self.username is not None and self.username != "":
            u = quote(self.username, safe="")
            p = quote(self.password or "", safe="")
            auth = f"{u}:{p}@"
        host_part = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"socks5://{auth}{host_part}:{self.port}"

    def proxy_authorization_header(self) -> str | None:
        if not self.username and not self.password:
            return None
        raw = f"{self.username or ''}:{self.password or ''}".encode()
        return "Basic " + base64.b64encode(raw).decode("ascii")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProxyUpstreamConfig:
        proto = str(data.get("protocol") or "http").strip().lower()
        if proto not in {"http", "https", "socks5", "socks5h"}:
            raise ValueError(f"Unsupported proxy protocol: {proto}")
        raw_bypass = data.get("bypass_hosts") or []
        if isinstance(raw_bypass, str):
            bypass_hosts = [item.strip().lower() for item in raw_bypass.split(",") if item.strip()]
        else:
            bypass_hosts = [str(item).strip().lower() for item in raw_bypass if str(item).strip()]
        port_val = int(data.get("port") or 8080)
        if not 1 <= port_val <= 65535:
            raise ValueError("Proxy port must be between 1 and 65535")
        return cls(
            enabled=bool(data.get("enabled", False)),
            fail_closed=bool(data.get("fail_closed", True)),
            label=str(data.get("label") or ("Upstream Proxy" if data.get("enabled") else "Direct")).strip()[:80],
            protocol=proto,  # type: ignore[arg-type]
            host=str(data.get("host") or "").strip(),
            port=port_val,
            username=str(data["username"]) if data.get("username") is not None else None,
            password=str(data["password"]) if data.get("password") is not None else None,
            bypass_hosts=bypass_hosts,
        )


async def probe_proxy_exit_ip(
    cfg: ProxyUpstreamConfig,
    *,
    timeout_seconds: float = 12.0,
) -> dict[str, Any]:
    """Probe public exit IP and latency through ``cfg`` without disturbing active browser tabs."""
    proxy_url = cfg.to_httpx_proxy_url()
    started = time.monotonic()
    last_error: str | None = None

    endpoints = (
        ("https://api.ipify.org?format=json", True),
        ("https://ifconfig.me/ip", False),
    )
    try:
        async with httpx.AsyncClient(
            proxy=proxy_url,
            timeout=timeout_seconds,
            follow_redirects=True,
        ) as client:
            for url, expect_json in endpoints:
                try:
                    resp = await client.get(url, headers={"Accept": "application/json, text/plain"})
                    if resp.status_code >= 400:
                        last_error = f"HTTP {resp.status_code} from {url}"
                        continue
                    exit_ip = ""
                    if expect_json:
                        parsed = resp.json()
                        if isinstance(parsed, dict):
                            exit_ip = str(parsed.get("ip") or "").strip()
                    else:
                        exit_ip = resp.text.strip().splitlines()[0].strip()
                    if exit_ip:
                        ipaddress.ip_address(exit_ip)
                        return {
                            "ok": True,
                            "exit_ip": exit_ip,
                            "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
                            "error": None,
                        }
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"

    return {
        "ok": False,
        "exit_ip": None,
        "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
        "error": last_error or "Failed to probe exit IP",
    }


async def _pipe_streams(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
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


def _send_http_error(writer: asyncio.StreamWriter, status_line: str, message: str) -> None:
    body = message.encode("utf-8")
    resp = (
        f"HTTP/1.1 {status_line}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    writer.write(resp)


class BrowserProxyRelay:
    """Local HTTP proxy (CONNECT + plain HTTP) supporting Direct and authenticated HTTP/HTTPS/SOCKS5 upstreams."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8888,
        require_sync: bool = False,
        connect_timeout: float = 20.0,
    ) -> None:
        self._host = host
        self._port = port
        self._require_sync = require_sync
        self._configured = not require_sync
        self._config = ProxyUpstreamConfig()
        self._connect_timeout = connect_timeout
        self._server: asyncio.Server | None = None

    @property
    def port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def config(self) -> ProxyUpstreamConfig:
        return self._config

    def set_upstream(self, cfg: ProxyUpstreamConfig) -> None:
        """Atomically swap upstream proxy configuration without dropping active listeners."""
        self._config = cfg
        self._configured = True

    def health_payload(self) -> dict[str, Any]:
        mode = (
            "unconfigured"
            if not self._configured
            else ("upstream" if self._config.enabled and self._config.host else "direct")
        )
        return {
            "ok": True,
            "configured": self._configured,
            "require_sync": self._require_sync,
            "mode": mode,
            "enabled": self._config.enabled,
            "fail_closed": self._config.fail_closed,
            "label": self._config.label,
            "protocol": self._config.protocol if self._config.enabled else None,
            "host": self._config.host if self._config.enabled else None,
            "port": self._config.port if self._config.enabled else None,
        }

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle_client, self._host, self._port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _open_upstream_tunnel(self, target_host: str, target_port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        cfg = self._config
        if cfg.protocol in {"socks5", "socks5h"}:
            proxy = SocksProxy.from_url(cfg.to_socks_url(), rdns=True)
            sock = await asyncio.wait_for(
                proxy.connect(dest_host=target_host, dest_port=target_port),
                timeout=self._connect_timeout,
            )
            return await asyncio.open_connection(sock=sock)

        ssl_ctx = ssl.create_default_context() if cfg.protocol == "https" else None
        up_reader, up_writer = await asyncio.wait_for(
            asyncio.open_connection(cfg.host, cfg.port, ssl=ssl_ctx),
            timeout=self._connect_timeout,
        )
        try:
            auth_hdr = cfg.proxy_authorization_header()
            connect_lines = [
                f"CONNECT {target_host}:{target_port} HTTP/1.1",
                f"Host: {target_host}:{target_port}",
                "Proxy-Connection: Keep-Alive",
            ]
            if auth_hdr:
                connect_lines.append(f"Proxy-Authorization: {auth_hdr}")
            up_writer.write(("\r\n".join(connect_lines) + "\r\n\r\n").encode("latin-1"))
            await up_writer.drain()

            raw_resp = await asyncio.wait_for(_read_http_head(up_reader), timeout=self._connect_timeout)
            first_line = raw_resp.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            parts = first_line.split(" ", 2)
            code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 502
            if code != 200:
                raise ConnectionError(f"Upstream proxy rejected CONNECT ({first_line})")
            return up_reader, up_writer
        except Exception:
            up_writer.close()
            raise

    async def _open_direct_tunnel(self, target_host: str, target_port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        safe_ip = await resolve_safe_destination_ip(target_host, target_port)
        return await asyncio.wait_for(
            asyncio.open_connection(safe_ip, target_port),
            timeout=self._connect_timeout,
        )

    async def _connect_destination(
        self, target_host: str, target_port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bool]:
        """Connect directly or via upstream; returns (reader, writer, via_http_proxy_direct_forward)."""
        if is_destination_blocked(target_host):
            raise PermissionError(f"Blocked unsafe destination '{target_host}'")

        cfg = self._config
        use_upstream = bool(cfg.enabled and cfg.host and not cfg.should_bypass(target_host))
        if not use_upstream:
            r, w = await self._open_direct_tunnel(target_host, target_port)
            return r, w, False

        try:
            r, w = await self._open_upstream_tunnel(target_host, target_port)
            return r, w, False
        except Exception as exc:
            if cfg.fail_closed:
                raise ConnectionError(f"Proxy upstream unreachable (fail-closed): {exc}") from exc
            r, w = await self._open_direct_tunnel(target_host, target_port)
            return r, w, False

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        up_writer: asyncio.StreamWriter | None = None
        try:
            head_raw = await asyncio.wait_for(_read_http_head(client_reader), timeout=15.0)
            if not head_raw or b"\r\n\r\n" not in head_raw:
                return

            head_bytes, leftover = head_raw.split(b"\r\n\r\n", 1)
            lines = head_bytes.decode("latin-1", errors="replace").split("\r\n")
            request_line = lines[0]
            parts = request_line.split(" ")
            if len(parts) < 3:
                _send_http_error(client_writer, "400 Bad Request", "Malformed proxy request")
                await client_writer.drain()
                return

            method, target, version = parts[0].upper(), parts[1], parts[2]
            if not self._configured:
                _send_http_error(
                    client_writer,
                    "503 Service Unavailable",
                    "Browser proxy relay waiting for OAS configuration sync",
                )
                await client_writer.drain()
                return

            if method == "CONNECT":
                host, port = _parse_authority(target, default_port=443)
                if is_destination_blocked(host):
                    _send_http_error(client_writer, "403 Forbidden", "Blocked internal/SSRF host")
                    await client_writer.drain()
                    return
                try:
                    up_reader, up_writer, _ = await self._connect_destination(host, port)
                except PermissionError as exc:
                    _send_http_error(client_writer, "403 Forbidden", str(exc))
                    await client_writer.drain()
                    return
                except Exception as exc:
                    _send_http_error(client_writer, "502 Bad Gateway", str(exc))
                    await client_writer.drain()
                    return

                client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await client_writer.drain()
                if leftover:
                    up_writer.write(leftover)
                    await up_writer.drain()
                await asyncio.gather(
                    _pipe_streams(client_reader, up_writer),
                    _pipe_streams(up_reader, client_writer),
                    return_exceptions=True,
                )
                return

            # Plain HTTP proxy request (e.g. GET http://example.com/path HTTP/1.1)
            parsed = urlsplit(target)
            if parsed.scheme.lower() != "http" or not parsed.hostname:
                _send_http_error(client_writer, "400 Bad Request", "Expected http:// absolute URL")
                await client_writer.drain()
                return
            host = parsed.hostname
            port = parsed.port or 80
            if is_destination_blocked(host):
                _send_http_error(client_writer, "403 Forbidden", "Blocked internal/SSRF host")
                await client_writer.drain()
                return

            cfg = self._config
            use_http_upstream = (
                cfg.enabled
                and bool(cfg.host)
                and not cfg.should_bypass(host)
                and cfg.protocol in {"http", "https"}
            )
            try:
                if use_http_upstream:
                    ssl_ctx = ssl.create_default_context() if cfg.protocol == "https" else None
                    try:
                        up_reader, up_writer = await asyncio.wait_for(
                            asyncio.open_connection(cfg.host, cfg.port, ssl=ssl_ctx),
                            timeout=self._connect_timeout,
                        )
                    except Exception as exc:
                        if cfg.fail_closed:
                            raise ConnectionError(f"Proxy upstream unreachable (fail-closed): {exc}") from exc
                        up_reader, up_writer = await self._open_direct_tunnel(host, port)
                        use_http_upstream = False
                else:
                    up_reader, up_writer, _ = await self._connect_destination(host, port)
            except PermissionError as exc:
                _send_http_error(client_writer, "403 Forbidden", str(exc))
                await client_writer.drain()
                return
            except Exception as exc:
                _send_http_error(client_writer, "502 Bad Gateway", str(exc))
                await client_writer.drain()
                return

            filtered_headers: list[str] = []
            for hdr_line in lines[1:]:
                low = hdr_line.lower()
                if low.startswith(("proxy-connection:", "proxy-authorization:")):
                    continue
                if hdr_line.strip():
                    filtered_headers.append(hdr_line)

            if use_http_upstream:
                req_target = target
                auth_hdr = cfg.proxy_authorization_header()
                if auth_hdr:
                    filtered_headers.append(f"Proxy-Authorization: {auth_hdr}")
            else:
                path_part = parsed.path or "/"
                if parsed.query:
                    path_part = f"{path_part}?{parsed.query}"
                req_target = path_part

            outbound_head = (
                f"{method} {req_target} {version}\r\n" + "\r\n".join(filtered_headers) + "\r\n\r\n"
            ).encode("latin-1")
            assert up_writer is not None
            up_writer.write(outbound_head)
            if leftover:
                up_writer.write(leftover)
            await up_writer.drain()

            await asyncio.gather(
                _pipe_streams(client_reader, up_writer),
                _pipe_streams(up_reader, client_writer),
                return_exceptions=True,
            )
        except Exception:
            pass
        finally:
            if up_writer is not None:
                with contextlib.suppress(Exception):
                    up_writer.close()
            with contextlib.suppress(Exception):
                client_writer.close()


def _parse_authority(authority: str, *, default_port: int) -> tuple[str, int]:
    raw = authority.strip()
    if raw.startswith("["):
        end_idx = raw.find("]")
        if end_idx != -1:
            host = raw[1:end_idx]
            rest = raw[end_idx + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, default_port
    if ":" in raw:
        h, p = raw.rsplit(":", 1)
        if p.isdigit():
            return h, int(p)
    return raw, default_port


class ProxyRelayControlServer:
    """Minimal authenticated HTTP control server (:8889) for hot-reloading BrowserProxyRelay."""

    def __init__(
        self,
        relay: BrowserProxyRelay,
        *,
        host: str = "127.0.0.1",
        port: int = 8889,
        bearer_token: str | None = None,
    ) -> None:
        self._relay = relay
        self._host = host
        self._port = port
        self._bearer_token = (bearer_token or "").strip() or None
        self._server: asyncio.Server | None = None

    @property
    def port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle_http, self._host, self._port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def _authorized(self, headers: dict[str, str]) -> bool:
        if not self._bearer_token:
            return True
        auth = headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return False
        token = auth[7:].strip()
        return hmac.compare_digest(token.encode("utf-8"), self._bearer_token.encode("utf-8"))

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head_raw = await asyncio.wait_for(_read_http_head(reader), timeout=5.0)
            if not head_raw or b"\r\n\r\n" not in head_raw:
                return
            head_bytes, leftover = head_raw.split(b"\r\n\r\n", 1)
            lines = head_bytes.decode("latin-1", errors="replace").split("\r\n")
            req_parts = lines[0].split(" ")
            if len(req_parts) < 2:
                return
            method, path = req_parts[0].upper(), req_parts[1].split("?", 1)[0]
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            content_len = int(headers.get("content-length", "0") or 0)
            body = bytearray(leftover)
            while len(body) < content_len:
                chunk = await asyncio.wait_for(reader.read(content_len - len(body)), timeout=5.0)
                if not chunk:
                    break
                body.extend(chunk)
            body_bytes = bytes(body[:content_len]) if content_len > 0 else b""

            if method == "GET" and path == "/health":
                self._write_json(writer, 200, "OK", self._relay.health_payload())
                await writer.drain()
                return

            if method in {"PUT", "POST"} and path == "/config":
                if not self._authorized(headers):
                    self._write_json(writer, 403, "Forbidden", {"detail": "Invalid relay bearer token"})
                    await writer.drain()
                    return
                try:
                    payload = json.loads(body_bytes.decode("utf-8") or "{}")
                    cfg = ProxyUpstreamConfig.from_dict(payload)
                except Exception as exc:
                    self._write_json(writer, 422, "Unprocessable Entity", {"detail": str(exc)})
                    await writer.drain()
                    return
                self._relay.set_upstream(cfg)
                self._write_json(writer, 200, "OK", self._relay.health_payload())
                await writer.drain()
                return

            self._write_json(writer, 404, "Not Found", {"detail": "Not found"})
            await writer.drain()
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    @staticmethod
    def _write_json(
        writer: asyncio.StreamWriter, status_code: int, status_text: str, payload: dict[str, Any]
    ) -> None:
        raw = json.dumps(payload).encode("utf-8")
        writer.write(
            (
                f"HTTP/1.1 {status_code} {status_text}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(raw)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            + raw
        )


async def _serve_forever_cli() -> None:
    relay_host = os.environ.get("OAS_BROWSER_RELAY_LISTEN_HOST", "127.0.0.1")
    relay_port = int(os.environ.get("OAS_SHARED_BROWSER_PROXY_RELAY_PORT", "8888"))
    ctrl_host = os.environ.get("OAS_BROWSER_RELAY_CONTROL_HOST", "0.0.0.0")
    ctrl_port = int(os.environ.get("OAS_BROWSER_RELAY_CONTROL_PORT", "8889"))
    token = os.environ.get("OAS_BROWSER_RELAY_TOKEN")
    require_sync = os.environ.get("OAS_BROWSER_RELAY_REQUIRE_SYNC", "true").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    relay = BrowserProxyRelay(host=relay_host, port=relay_port, require_sync=require_sync)
    control = ProxyRelayControlServer(relay, host=ctrl_host, port=ctrl_port, bearer_token=token)
    await relay.start()
    await control.start()
    try:
        await asyncio.Future()
    finally:
        await control.stop()
        await relay.stop()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve_forever_cli())
