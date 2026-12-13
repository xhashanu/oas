"""FastAPI application factory mounting /api/v1/*, /u/{token}, /health/*, /ws/dashboard, and static SPA."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from oas.config import Settings, get_settings
from oas.container import ServiceContainer, build_container
from oas.db.migrate import ensure_database_migrated
from oas.domain.errors import (
    BrowserBusyHumanError,
    ConflictError,
    ExternalRateLimitError,
    NotFoundError,
    PolicyDeniedError,
    ProxyUnreachableError,
    SSRFBlockedError,
    TabBudgetExhaustedError,
    TransientVerificationError,
    ValidationError,
    WorkspaceAuthError,
)
from oas.observability import configure_logging, get_logger
from oas.runtime.scheduler import SchedulerRuntime
from oas.runtime.worker import WorkerRuntime
from oas.transport.api.middleware import CorrelationAndMetricsMiddleware
from oas.transport.api.routes import (
    agents,
    analytics,
    auth,
    backlinks,
    browser,
    catalog,
    config,
    credentials,
    domains,
    drafts,
    engineering,
    goals,
    health,
    jobs,
    keywords,
    overview,
    prospects,
    queries,
    replies,
    seo_audits,
    suppression,
    system,
    unsubscribe,
    workspaces,
)
from oas.transport.api.ws import WebSocketManager


def create_app(
    settings: Settings | None = None,
    *,
    container: ServiceContainer | None = None,
    embedded_worker: bool = False,
    worker_concurrency: int = 2,
    embedded_scheduler: bool = False,
) -> FastAPI:
    """Create configured FastAPI app with single /api/v1 prefix and clean lifespan."""
    cfg = settings or (container.settings if container is not None else get_settings())
    configure_logging(cfg.log_level, json_output=cfg.env == "prod")

    ws_manager = WebSocketManager()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.env != "test":
            await asyncio.to_thread(ensure_database_migrated, cfg.database_url)
        owns_container = container is None
        app_container = container or build_container(cfg)
        app.state.container = app_container
        app.state.ws_manager = ws_manager

        worker_runtime: WorkerRuntime | None = None
        scheduler_runtime: SchedulerRuntime | None = None
        unsub_browser_lease = app_container.shared_browser.register_lease_listener(
            ws_manager.on_browser_lease_changed
        )
        if cfg.shared_browser_enabled:
            with contextlib.suppress(Exception):
                await app_container.shared_browser.ensure_relay_synced(only_if_unconfigured=False)
        await ws_manager.start_relay(app_container)
        if embedded_worker:
            worker_runtime = WorkerRuntime(app_container, concurrency=worker_concurrency)
            await worker_runtime.start()
        if embedded_scheduler:
            scheduler_runtime = SchedulerRuntime(app_container)
            await scheduler_runtime.start()

        try:
            yield
        finally:
            unsub_browser_lease()
            if scheduler_runtime is not None:
                await scheduler_runtime.stop()
            if worker_runtime is not None:
                await worker_runtime.stop()
            await ws_manager.stop_relay()
            if owns_container:
                await app_container.close()

    app = FastAPI(
        title="Outreach Agent System (OAS) v2.0",
        description="Execution Plane, Guardrail Enforcer & Google Workspace Host",
        version="2.0.0",
        lifespan=lifespan,
        docs_url="/docs" if cfg.env != "prod" else None,
        redoc_url=None,
    )
    if container is not None:
        app.state.container = container
        app.state.ws_manager = ws_manager

    app.add_middleware(CorrelationAndMetricsMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Correlation-ID", "X-OAS-API-Key"],
    )

    # Domain -> HTTP status mapping
    def _register_error_handler(
        exc_cls: type[Exception], status_code: int, *, code: str | None = None
    ) -> None:
        @app.exception_handler(exc_cls)
        async def _handler(_req: Request, exc: Exception) -> JSONResponse:
            detail: dict[str, Any] = {"detail": str(exc)}
            if isinstance(exc, PolicyDeniedError):
                detail["code"] = exc.code
            elif code is not None:
                detail["code"] = code
            return JSONResponse(status_code=status_code, content=detail)

    _register_error_handler(NotFoundError, status.HTTP_404_NOT_FOUND)
    _register_error_handler(ConflictError, status.HTTP_409_CONFLICT)
    _register_error_handler(
        BrowserBusyHumanError, status.HTTP_409_CONFLICT, code="BROWSER_BUSY_HUMAN"
    )
    _register_error_handler(
        TabBudgetExhaustedError, status.HTTP_409_CONFLICT, code="TAB_BUDGET_EXHAUSTED"
    )
    _register_error_handler(PolicyDeniedError, status.HTTP_403_FORBIDDEN)
    _register_error_handler(ValidationError, status.HTTP_422_UNPROCESSABLE_CONTENT)
    _register_error_handler(SSRFBlockedError, status.HTTP_400_BAD_REQUEST)
    _register_error_handler(WorkspaceAuthError, status.HTTP_401_UNAUTHORIZED)
    _register_error_handler(ExternalRateLimitError, status.HTTP_429_TOO_MANY_REQUESTS)
    _register_error_handler(
        ProxyUnreachableError, status.HTTP_503_SERVICE_UNAVAILABLE, code="PROXY_UNREACHABLE"
    )
    _register_error_handler(
        TransientVerificationError,
        status.HTTP_503_SERVICE_UNAVAILABLE,
        code="TRANSIENT_VERIFICATION_ERROR",
    )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        corr_id = getattr(request.state, "correlation_id", None)
        get_logger(__name__).exception(
            "unhandled_api_exception",
            path=request.url.path,
            method=request.method,
            correlation_id=corr_id,
            error=str(exc),
        )
        msg = (
            "Internal server error"
            if cfg.env == "prod"
            else f"{type(exc).__name__}: {exc}"
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": msg, "code": "INTERNAL_ERROR", "correlation_id": corr_id},
        )

    # Public RFC 8058 + health routes at root
    app.include_router(health.router)
    app.include_router(unsubscribe.router)

    # Authenticated WebSocket endpoints
    @app.websocket("/ws/dashboard")
    async def websocket_dashboard(websocket: WebSocket) -> None:
        await ws_manager.handle_connection(websocket, app.state.container)

    @app.websocket("/ws/browser/live")
    async def websocket_browser_live(websocket: WebSocket) -> None:
        await ws_manager.handle_browser_live(websocket, app.state.container)

    # Mount all REST routers ONCE under /api/v1
    for sub_router in (
        agents.router,
        auth.router,
        workspaces.router,
        backlinks.router,
        browser.router,
        catalog.router,
        overview.router,
        analytics.router,
        keywords.router,
        seo_audits.router,
        goals.router,
        engineering.router,
        domains.router,
        credentials.router,
        prospects.router,
        drafts.router,
        replies.router,
        queries.router,
        suppression.router,
        jobs.router,
        config.router,
        system.router,
    ):
        app.include_router(sub_router, prefix="/api/v1")

    # Static SPA bundle (built by Vite into src/oas/transport/api/static/)
    static_dir = Path(__file__).parent / "static"
    assets_dir = static_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/", include_in_schema=False)
    async def spa_index() -> Any:
        index_file = static_dir / "index.html"
        if index_file.exists():
            return FileResponse(
                index_file,
                headers={"Cache-Control": "no-store, max-age=0"},
            )
        return HTMLResponse(
            "<html><body style='font-family:system-ui;padding:2rem;'>"
            "<h1>OAS v2.0 API Running</h1>"
            "<p>Build frontend SPA via <code>npm.cmd --prefix frontend run build</code>.</p>"
            "</body></html>"
        )

    return app
