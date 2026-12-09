"""Authenticated WebSocket connection manager, Redis/in-process relay, and Live Browser WS proxy."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import websockets
from fastapi import WebSocket, WebSocketDisconnect

from oas.container import ServiceContainer
from oas.infra.shared_browser_manager import CdpScreencastBridge
from oas.observability import get_logger

logger = get_logger(__name__)


class WebSocketManager:
    """Manages active authenticated dashboard WebSockets and Live Browser live streams."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._browser_interactive_sockets: set[WebSocket] = set()
        self._browser_observer_sockets: set[WebSocket] = set()
        self._relay_task: asyncio.Task[None] | None = None

    async def start_relay(self, container: ServiceContainer) -> None:
        if self._relay_task is not None:
            return

        async def _relay() -> None:
            async with container.bus.subscribe("oas:events") as queue:
                while True:
                    event = await queue.get()
                    await self.broadcast(event)
                    if event.get("type") == "browser.lease_updated" and isinstance(
                        event.get("payload"), dict
                    ):
                        await self.on_browser_lease_changed(event["payload"])

        self._relay_task = asyncio.create_task(_relay())

    async def stop_relay(self) -> None:
        if self._relay_task is not None:
            self._relay_task.cancel()
            await asyncio.gather(self._relay_task, return_exceptions=True)
            self._relay_task = None
        for ws in list(
            self._connections | self._browser_interactive_sockets | self._browser_observer_sockets
        ):
            with contextlib.suppress(Exception):
                await ws.close()
        self._connections.clear()
        self._browser_interactive_sockets.clear()
        self._browser_observer_sockets.clear()

    async def on_browser_lease_changed(self, lease: dict[str, Any]) -> None:
        """Close mismatched interactive/observer sockets immediately so UI reconnects on the right mode."""
        state = str(lease.get("lease_state") or "idle")
        if state == "human_control":
            # Observer (:6081) clients should reconnect to :6080 for interactive input
            targets = list(self._browser_observer_sockets)
        else:
            # Interactive (:6080) clients must be disconnected immediately on release/expiry/bot takeover
            targets = list(self._browser_interactive_sockets)
        for ws in targets:
            with contextlib.suppress(Exception):
                await ws.close(code=1012, reason="Browser lease mode changed")

    async def broadcast(self, message: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._connections.discard(ws)

    async def handle_connection(self, websocket: WebSocket, container: ServiceContainer) -> None:
        ticket = websocket.query_params.get("ticket", "")
        principal = await container.auth.consume_ws_ticket(ticket)
        if principal is None or (
            "admin:*" not in principal.scopes and "dashboard:read" not in principal.scopes
        ):
            await websocket.close(code=4401, reason="Invalid or expired WebSocket ticket")
            return

        await websocket.accept()
        self._connections.add(websocket)
        await websocket.send_json(
            {"type": "ws.connected", "payload": {"sub": principal.sub, "role": principal.role}}
        )
        try:
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            self._connections.discard(websocket)

    async def handle_browser_live(self, websocket: WebSocket, container: ServiceContainer) -> None:
        """Owner-only live browser WebSocket proxy (noVNC :6080/:6081 or CDP screencast)."""
        ticket = websocket.query_params.get("ticket", "")
        principal = await container.auth.consume_ws_ticket(ticket)
        if principal is None:
            await websocket.close(code=4401, reason="Invalid or expired WebSocket ticket")
            return
        has_owner_scope = "admin:*" in principal.scopes or (
            "dashboard:write" in principal.scopes and "agent:mcp" not in principal.scopes
        )
        if not has_owner_scope:
            await websocket.close(code=4403, reason="Owner dashboard:write scope required")
            return

        if not container.settings.shared_browser_enabled:
            await websocket.close(code=4404, reason="Shared persistent browser is disabled")
            return

        async with container.uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
        lease_state = str(lease.get("lease_state") or "idle")
        is_human = lease_state == "human_control"

        if container.settings.shared_browser_mode == "novnc_proxy":
            await self._proxy_novnc(
                websocket=websocket,
                container=container,
                is_human=is_human,
            )
            return

        await self._proxy_cdp_screencast(
            websocket=websocket,
            container=container,
            initial_is_human=is_human,
            lease_state=lease_state,
            tab_id=lease.get("active_tab_id"),
        )

    async def _proxy_novnc(
        self,
        *,
        websocket: WebSocket,
        container: ServiceContainer,
        is_human: bool,
    ) -> None:
        upstream_url = (
            container.settings.shared_browser_vnc_ws_url
            if is_human
            else container.settings.shared_browser_vnc_readonly_ws_url
        )
        requested_protos = [p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        subprotocol = "binary" if "binary" in requested_protos else None
        await websocket.accept(subprotocol=subprotocol)

        bucket = self._browser_interactive_sockets if is_human else self._browser_observer_sockets
        bucket.add(websocket)
        try:
            async with websockets.connect(
                upstream_url,
                subprotocols=["binary"],  # type: ignore[list-item]
                max_size=None,
                open_timeout=5.0,
            ) as upstream_ws:
                async def _client_to_upstream() -> None:
                    while True:
                        msg = await websocket.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if msg.get("bytes") is not None:
                            await upstream_ws.send(msg["bytes"])
                        elif msg.get("text") is not None:
                            await upstream_ws.send(msg["text"])

                async def _upstream_to_client() -> None:
                    async for frame in upstream_ws:
                        if isinstance(frame, (bytes, bytearray)):
                            await websocket.send_bytes(bytes(frame))
                        else:
                            await websocket.send_text(str(frame))

                t_c2u = asyncio.create_task(_client_to_upstream())
                t_u2c = asyncio.create_task(_upstream_to_client())
                done, pending = await asyncio.wait(
                    {t_c2u, t_u2c}, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
                await asyncio.gather(*pending, *done, return_exceptions=True)
        except (WebSocketDisconnect, OSError, Exception) as exc:
            logger.debug("novnc_ws_proxy_closed", error=str(exc))
        finally:
            bucket.discard(websocket)
            with contextlib.suppress(Exception):
                await websocket.close()

    async def _proxy_cdp_screencast(
        self,
        *,
        websocket: WebSocket,
        container: ServiceContainer,
        initial_is_human: bool,
        lease_state: str,
        tab_id: str | None,
    ) -> None:
        await websocket.accept()
        bucket = (
            self._browser_interactive_sockets
            if initial_is_human
            else self._browser_observer_sockets
        )
        bucket.add(websocket)
        bridge: CdpScreencastBridge | None = None
        human_flag = initial_is_human

        try:
            version_info = await container.shared_browser.manager.ensure_running()
            if version_info is None:
                await websocket.send_json(
                    {"type": "error", "detail": "Shared browser daemon is unavailable"}
                )
                await websocket.close(code=1011)
                return

            tabs = await container.shared_browser.manager.list_tabs()
            target_tab = next((t for t in tabs if tab_id and t["id"] == tab_id), None) or (
                tabs[0] if tabs else None
            )
            if target_tab is None or not target_tab.get("ws_url"):
                await websocket.send_json(
                    {"type": "error", "detail": "No active browser tab found"}
                )
                await websocket.close(code=1011)
                return

            await websocket.send_json(
                {
                    "type": "browser.ws_ready",
                    "mode": "cdp_screencast",
                    "lease_state": lease_state,
                    "tab_id": target_tab["id"],
                    "url": target_tab["url"],
                }
            )

            async def _send_json(payload: dict[str, Any]) -> None:
                await websocket.send_json(payload)

            bridge = CdpScreencastBridge(
                tab_ws_url=str(target_tab["ws_url"]),
                send_client_json=_send_json,
                is_human_control=lambda: human_flag,
            )

            async def _recv_client() -> None:
                nonlocal human_flag
                while True:
                    raw = await websocket.receive_text()
                    if raw == "ping":
                        await websocket.send_json({"type": "pong"})
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("type") == "sync_lease":
                        async with container.uow_factory() as uow:
                            cur = await uow.shared_browser.get_state(auto_reclaim=True)
                        human_flag = cur.get("lease_state") == "human_control"
                        continue
                    async with container.uow_factory() as uow:
                        cur = await uow.shared_browser.get_state(auto_reclaim=True)
                    human_flag = cur.get("lease_state") == "human_control"
                    if human_flag and bridge is not None:
                        await bridge.handle_client_input(msg)

            t_stream = asyncio.create_task(bridge.run())
            t_recv = asyncio.create_task(_recv_client())
            done, pending = await asyncio.wait(
                {t_stream, t_recv}, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, *done, return_exceptions=True)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("cdp_screencast_ws_closed", error=str(exc))
        finally:
            if bridge is not None:
                bridge.stop()
            bucket.discard(websocket)
            with contextlib.suppress(Exception):
                await websocket.close()
