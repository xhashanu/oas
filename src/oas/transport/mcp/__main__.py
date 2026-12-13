"""Standalone MCPServer entrypoint supporting stdio and authenticated HTTP/SSE."""

from __future__ import annotations

import asyncio

import uvicorn

from oas.config import get_settings
from oas.container import build_container
from oas.db.migrate import ensure_database_migrated
from oas.observability import configure_logging, get_logger
from oas.transport.mcp.server import build_mcp_http_app, build_mcp_server

logger = get_logger(__name__)


async def _run_stdio() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env == "prod")
    if settings.env != "test":
        await asyncio.to_thread(ensure_database_migrated, settings.database_url)
    container = build_container(settings)
    mcp = build_mcp_server(container)
    try:
        await mcp.run_stdio_async()
    finally:
        await container.close()


def main(
    *,
    transport: str = "stdio",
    host: str | None = None,
    port: int | None = None,
) -> None:
    """Launch OAS MCPServer over stdio or authenticated HTTP/SSE."""
    settings = get_settings()
    if transport == "stdio":
        asyncio.run(_run_stdio())
        return

    configure_logging(settings.log_level, json_output=settings.env == "prod")
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)
    container = build_container(settings)
    asgi_app, _ = build_mcp_http_app(container, close_container_on_shutdown=True)
    bind_host = host or settings.mcp_host
    bind_port = port or settings.mcp_port
    logger.info("starting_mcp_http", host=bind_host, port=bind_port)
    uvicorn.run(asgi_app, host=bind_host, port=bind_port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    main()
