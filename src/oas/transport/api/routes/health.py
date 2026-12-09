"""Liveness, readiness, and Prometheus metrics endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import JSONResponse

from oas.observability import render_prometheus_metrics
from oas.transport.api.deps import get_container

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "alive", "version": "2.0.0"}


@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    ok, payload = await get_container(request).health.readiness()
    code = status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(content=payload, status_code=code)


@router.get("/metrics")
async def prometheus_metrics(request: Request) -> Response:
    try:
        await get_container(request).reporting.collect_quota_and_sync_telemetry()
    except Exception:
        pass
    content, media_type = render_prometheus_metrics()
    return Response(content=content, media_type=media_type)
