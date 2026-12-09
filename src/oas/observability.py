"""Structured logging and Prometheus metrics for OAS v2.0."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS_TOTAL = Counter(
    "oas_http_requests_total",
    "Total HTTP API requests",
    labelnames=["method", "path", "status"],
)
JOBS_PROCESSED_TOTAL = Counter(
    "oas_jobs_processed_total",
    "Total background jobs processed",
    labelnames=["job_type", "status"],
)
JOB_DURATION_SECONDS = Histogram(
    "oas_job_duration_seconds",
    "Background job execution latency",
    labelnames=["job_type"],
)
EMAILS_SENT_TOTAL = Counter(
    "oas_emails_sent_total",
    "Total outreach send attempts",
    labelnames=["sender_domain", "status"],
)
GUARDRAIL_DENIALS_TOTAL = Counter(
    "oas_guardrail_denials_total",
    "Total guardrail policy denials",
    labelnames=["action", "code"],
)
QUEUE_DEPTH_GAUGE = Gauge(
    "oas_queue_depth",
    "Current background job queue depth by status",
    labelnames=["status"],
)
AUTH_RATE_LIMIT_DENIALS_TOTAL = Counter(
    "oas_auth_rate_limit_denials_total",
    "Total login auth requests blocked by sliding-window rate limiting",
    labelnames=["route"],
)
API_QUOTA_USED_GAUGE = Gauge(
    "oas_api_quota_used",
    "Current daily external API quota units consumed",
    labelnames=["provider"],
)
API_QUOTA_LIMIT_GAUGE = Gauge(
    "oas_api_quota_limit",
    "Configured daily external API quota ceiling",
    labelnames=["provider"],
)
SYNC_CALLS_SAVED_GAUGE = Gauge(
    "oas_sync_calls_saved_total",
    "Cumulative external sync calls saved by SyncGuard",
    labelnames=["resource_key"],
)


def configure_logging(log_level: str = "INFO", json_output: bool = False) -> None:
    """Configure structlog and standard library logging without print statements."""
    level = getattr(logging, log_level.upper(), logging.INFO)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]

    renderer: Any = (
        structlog.processors.JSONRenderer()
        if json_output
        else structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    )

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger


def bind_context(**kwargs: Any) -> None:
    """Bind request, worker, or job correlation fields into structlog contextvars."""
    structlog.contextvars.bind_contextvars(**{k: v for k, v in kwargs.items() if v is not None})


def clear_context() -> None:
    """Clear structlog contextvars at request/job completion."""
    structlog.contextvars.clear_contextvars()


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Serialize latest Prometheus metrics and content type."""
    return generate_latest(), CONTENT_TYPE_LATEST
