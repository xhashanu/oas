"""Authenticated WebSocket connection manager and Redis/in-process event relay."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from oas.container import ServiceContainer
from oas.observability import get_logger

logger = get_logger(__name__)


class WebSocketManager:
    """Manages active authenticated dashboard WebSockets and fans out oas:events."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._relay_task: asyncio.Task[None] | None = None

    async def start_relay(self, container: ServiceContainer) -> None:
        if self._relay_task is not None:
            return

        async def _relay() -> None:
            async with container.bus.subscribe("oas:events") as queue:
                while True:
                    event = await queue.get()
                    await self.broadcast(event)

        self._relay_task = asyncio.create_task(_relay())

    async def stop_relay(self) -> None:
        if self._relay_task is not None:
            self._relay_task.cancel()
            await asyncio.gather(self._relay_task, return_exceptions=True)
            self._relay_task = None
        for ws in list(self._connections):
            try:
                await ws.close()
            except Exception:
                pass
        self._connections.clear()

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
