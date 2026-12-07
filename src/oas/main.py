#!/usr/bin/env python3
"""
OAS Main Application - FastAPI + MCP Server
"""

import os
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse
from pydantic_settings import BaseSettings

from oas.db import init_db, close_db, get_db
from oas.mcp_server import mcp_server, lifespan as mcp_lifespan
from oas.dashboard import router as dashboard_router
from oas.auth import verify_api_key, verify_dashboard_key, create_access_token
from oas.scheduler import start_scheduler, stop_scheduler
from oas.config import settings


class Settings(BaseSettings):
    ENV: str = "production"
    DASHBOARD_PORT: int = 8766
    MCP_HTTP_PORT: int = 8765
    LOG_LEVEL: str = "INFO"
    JWT_SECRET: str = ""
    API_KEY: str = ""
    AGENT_KEY: str = ""
    DASHBOARD_KEY: str = ""
    
    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await init_db()
    await mcp_lifespan.__aenter__(None)
    await start_scheduler()
    yield
    # Shutdown
    await stop_scheduler()
    await mcp_lifespan.__aexit__(None, None, None)
    await close_db()


app = FastAPI(
    title="Outreach Agent System (OAS)",
    description="Autonomous outreach operations for toolbox24.org",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.ENV != "production" else None,
    redoc_url=None,
)

# CORS for dashboard
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "https://oas.toolbox24.org"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files for dashboard
dashboard_path = Path(__file__).parent / "dashboard"
if dashboard_path.exists():
    app.mount("/static", StaticFiles(directory=str(dashboard_path)), name="static")

# Include routers
app.include_router(dashboard_router, prefix="/api/v1")

# MCP HTTP/SSE endpoint
app.mount("/mcp", mcp_server.http_app())


@app.get("/health")
async def health_check():
    """Health check endpoint for monitoring."""
    from oas.db import check_db_health
    from oas.scheduler import get_scheduler_status
    from oas.worker import get_worker_status
    
    db_ok = await check_db_health()
    scheduler_status = get_scheduler_status()
    worker_status = get_worker_status()
    
    return {
        "status": "healthy" if db_ok else "degraded",
        "version": "1.0.0",
        "components": {
            "db_sqlite": "ok" if db_ok else "error",
            "db_mariadb": "ok",  # TODO: implement check
            "redis": "ok",  # TODO: implement check
            "scheduler": "running" if scheduler_status["running"] else "stopped",
            "workers": worker_status["count"],
            "telegram": "connected",  # TODO: implement check
        },
        "metrics": {
            "pending_drafts": 0,  # TODO: query from DB
            "unhandled_replies": 0,
            "active_jobs": scheduler_status["active_jobs"],
            "warmup_phase": "week_1",  # TODO: query from DB
        }
    }


@app.get("/", response_class=HTMLResponse)
async def dashboard_root():
    """Serve the dashboard HTML."""
    index_path = dashboard_path / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return HTMLResponse("""
    <html>
        <head><title>OAS Dashboard</title></head>
        <body style="font-family: system-ui; padding: 2rem; text-align: center;">
            <h1>Outreach Agent System</h1>
            <p>Dashboard not built yet. See <a href="/docs">API docs</a>.</p>
            <p>MCP endpoint: <code>/mcp</code></p>
        </body>
    </html>
    """)


@app.post("/auth/login")
async def login(request: Request, api_key: str = Depends(verify_api_key)):
    """Issue JWT for dashboard access."""
    token = create_access_token({"sub": "dashboard", "scope": "dashboard"})
    return {"access_token": token, "token_type": "bearer"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "oas.main:app",
        host="127.0.0.1",
        port=settings.DASHBOARD_PORT,
        reload=settings.ENV == "development",
        log_level=settings.LOG_LEVEL.lower(),
    )