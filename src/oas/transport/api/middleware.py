"""Request correlation ID and Prometheus metrics middleware."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from oas.observability import HTTP_REQUESTS_TOTAL, bind_context, clear_context


class CorrelationAndMetricsMiddleware(BaseHTTPMiddleware):
    """Attach X-Correlation-ID, bind structlog context, and record request counts."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        corr_id = request.headers.get("X-Correlation-ID") or uuid.uuid4().hex
        request.state.correlation_id = corr_id
        bind_context(correlation_id=corr_id, method=request.method, path=request.url.path)
        try:
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = corr_id
            HTTP_REQUESTS_TOTAL.labels(
                method=request.method,
                path=request.url.path,
                status=str(response.status_code),
            ).inc()
            return response
        finally:
            clear_context()
