"""Unit & API tests for fail-closed browser_proxy_relay, Vault masking, and proxy test endpoint."""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import AsyncMock, patch

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.infra.browser_proxy_relay import (
    BrowserProxyRelay,
    ProxyRelayControlServer,
    ProxyUpstreamConfig,
    is_destination_blocked,
)
from oas.transport.api.app import create_app


async def test_proxy_relay_require_sync_ssrf_and_fail_closed_behavior() -> None:
    assert is_destination_blocked("127.0.0.1") is True
    assert is_destination_blocked("10.0.0.5") is True
    assert is_destination_blocked("169.254.169.254") is True
    assert is_destination_blocked("oas-api") is True
    assert is_destination_blocked("example.org") is False

    relay = BrowserProxyRelay(host="127.0.0.1", port=0, require_sync=True, connect_timeout=1.5)
    ctrl = ProxyRelayControlServer(relay, host="127.0.0.1", port=0, bearer_token="relay-secret-123")
    await relay.start()
    await ctrl.start()

    try:
        # 1. Before OAS pushes config -> relay must return 503 (zero IP leak on container restart)
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        writer.write(b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(4096), timeout=3.0)
        writer.close()
        assert b"503 Service Unavailable" in raw

        # 2. Unauthorized control push -> 403; Authorized push -> 200
        async with httpx.AsyncClient(trust_env=False) as client:
            bad = await client.put(
                f"http://127.0.0.1:{ctrl.port}/config",
                json={"enabled": True, "fail_closed": True, "protocol": "http", "host": "127.0.0.1", "port": 19999},
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert bad.status_code == 403

            # Grab an unused port so upstream fails immediately
            probe_sock = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
            dead_port = int(probe_sock.sockets[0].getsockname()[1])
            probe_sock.close()
            await probe_sock.wait_closed()

            ok = await client.put(
                f"http://127.0.0.1:{ctrl.port}/config",
                json={
                    "enabled": True,
                    "fail_closed": True,
                    "label": "Mobile 5G",
                    "protocol": "http",
                    "host": "127.0.0.1",
                    "port": dead_port,
                    "username": "u1",
                    "password": "p1",
                },
                headers={"Authorization": "Bearer relay-secret-123"},
            )
            assert ok.status_code == 200
            assert ok.json()["configured"] is True
            assert ok.json()["mode"] == "upstream"

        # 3. SSRF inside browser (CONNECT to oas-api or 169.254.169.254) -> 403 Forbidden
        for blocked in (b"oas-api:8766", b"169.254.169.254:80"):
            r_ssrf, w_ssrf = await asyncio.open_connection("127.0.0.1", relay.port)
            w_ssrf.write(b"CONNECT " + blocked + b" HTTP/1.1\r\nHost: " + blocked + b"\r\n\r\n")
            await w_ssrf.drain()
            resp_ssrf = await asyncio.wait_for(r_ssrf.read(4096), timeout=3.0)
            w_ssrf.close()
            assert b"403 Forbidden" in resp_ssrf

        # 4. Dead upstream with fail_closed=True -> 502 Bad Gateway (never falls back to Direct)
        r_fc, w_fc = await asyncio.open_connection("127.0.0.1", relay.port)
        w_fc.write(b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n\r\n")
        await w_fc.drain()
        resp_fc = await asyncio.wait_for(r_fc.read(4096), timeout=5.0)
        w_fc.close()
        assert b"502 Bad Gateway" in resp_fc

        # 5. Live HTTP upstream forwarding (CONNECT + plain GET)
        received_requests: list[bytes] = []

        async def _fake_http_upstream(up_r: asyncio.StreamReader, up_w: asyncio.StreamWriter) -> None:
            data = await up_r.read(4096)
            received_requests.append(data)
            if data.startswith(b"CONNECT "):
                up_w.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await up_w.drain()
                echo = await up_r.read(1024)
                up_w.write(b"ECHO:" + echo)
                await up_w.drain()
            else:
                up_w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\npong")
                await up_w.drain()
            with contextlib.suppress(Exception):
                up_w.close()

        up_srv = await asyncio.start_server(_fake_http_upstream, "127.0.0.1", 0)
        up_port = int(up_srv.sockets[0].getsockname()[1])
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                await client.put(
                    f"http://127.0.0.1:{ctrl.port}/config",
                    json={
                        "enabled": True,
                        "fail_closed": True,
                        "protocol": "http",
                        "host": "127.0.0.1",
                        "port": up_port,
                        "username": "mobile",
                        "password": "secret",
                    },
                    headers={"Authorization": "Bearer relay-secret-123"},
                )

            # Plain GET forwarded with Proxy-Authorization
            r_get, w_get = await asyncio.open_connection("127.0.0.1", relay.port)
            w_get.write(b"GET http://example.org/ping HTTP/1.1\r\nHost: example.org\r\n\r\n")
            await w_get.drain()
            raw_get = await asyncio.wait_for(r_get.read(4096), timeout=3.0)
            w_get.close()
            assert b"pong" in raw_get
            assert b"Proxy-Authorization: Basic" in received_requests[-1]

            # CONNECT forwarded with Proxy-Authorization
            r_conn, w_conn = await asyncio.open_connection("127.0.0.1", relay.port)
            w_conn.write(b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n")
            await w_conn.drain()
            head = await asyncio.wait_for(r_conn.readuntil(b"\r\n\r\n"), timeout=3.0)
            assert b"200 Connection Established" in head
            w_conn.write(b"hi")
            await w_conn.drain()
            echoed = await asyncio.wait_for(r_conn.read(1024), timeout=3.0)
            w_conn.close()
            assert echoed == b"ECHO:hi"
        finally:
            up_srv.close()
            await up_srv.wait_closed()
    finally:
        await ctrl.stop()
        await relay.stop()


async def test_proxy_api_vault_encryption_masking_and_probe(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert login.status_code == 200
        dash_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Agent key blocked
        assert (
            await client.get("/api/v1/browser/proxy", headers=agent_headers)
        ).status_code == 403

        # Save socks5h proxy with credentials (local Tailscale IP allowed)
        put_resp = await client.put(
            "/api/v1/browser/proxy",
            headers=dash_headers,
            json={
                "enabled": True,
                "fail_closed": True,
                "label": "Phone 5G",
                "protocol": "socks5h",
                "host": "100.64.0.12",
                "port": 1080,
                "username": "phoneuser",
                "password": "super-secret-password",
                "bypass_hosts": ["*.cdn.example.com"],
            },
        )
        assert put_resp.status_code == 200
        body = put_resp.json()
        assert body["enabled"] is True
        assert body["protocol"] == "socks5h"
        assert body["has_credentials"] is True
        assert body["username_masked"] == "p*******r"
        assert "password" not in body
        assert "super-secret-password" not in put_resp.text

        # RuntimeConfig /api/v1/config must never expose browser_proxy keys
        cfg_resp = await client.get("/api/v1/config", headers=dash_headers)
        assert cfg_resp.status_code == 200
        assert "browser_proxy" not in cfg_resp.text

        # Test endpoint probes exit IP using stored credentials
        with patch(
            "oas.services.shared_browser_service.probe_proxy_exit_ip",
            new=AsyncMock(
                return_value={"ok": True, "exit_ip": "203.0.113.77", "latency_ms": 42, "error": None}
            ),
        ) as probe_mock:
            test_resp = await client.post(
                "/api/v1/browser/proxy/test",
                headers=dash_headers,
                json={},
            )
            assert test_resp.status_code == 200
            assert test_resp.json()["exit_ip"] == "203.0.113.77"
            called_cfg: ProxyUpstreamConfig = probe_mock.call_args.args[0]
            assert called_cfg.password == "super-secret-password"
            assert called_cfg.protocol == "socks5h"
