"""Centralized DB-first sync freshness guard, single-flight locking, and backoff manager."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.errors import NotFoundError, PolicyDeniedError, ValidationError
from oas.infra.redis_client import EventBusClient
from oas.observability import SYNC_CALLS_SAVED_GAUGE, get_logger

logger = get_logger(__name__)

DEFAULT_FAILURE_BACKOFF_SECONDS = 900  # 15 minutes


@dataclass(frozen=True)
class SyncOutcome:
    """Result returned by a SyncGuard runner callback."""

    payload: dict[str, Any]
    etag: str | None = None
    record_state: bool = True


class SyncGuard:
    """Enforces single-flight locking, 24h cooldowns, dirty-hash checks, and 15m failure backoff."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        bus: EventBusClient,
        failure_backoff_seconds: int = DEFAULT_FAILURE_BACKOFF_SECONDS,
    ) -> None:
        self._uow_factory = uow_factory
        self._bus = bus
        self._failure_backoff_seconds = failure_backoff_seconds

    @staticmethod
    def is_owner_scope(actor_scope: str) -> bool:
        """Return True if actor_scope grants dashboard owner or admin privileges."""
        scopes = {s.strip() for s in actor_scope.split(",") if s.strip()}
        return "admin:*" in scopes or "dashboard:write" in scopes

    @classmethod
    def assert_force_allowed(cls, force: bool, actor_scope: str) -> None:
        """Reject force-bypass attempts from non-owner (agent) scopes."""
        if force and not cls.is_owner_scope(actor_scope):
            raise PolicyDeniedError(
                "FORCE_SYNC_OWNER_ONLY",
                "Only authenticated dashboard owner or admin can force-bypass sync cooldowns",
                status_code=403,
            )

    @staticmethod
    def compute_payload_hash(data: Any) -> str:
        """Compute deterministic SHA-256 hex digest over JSON-serializable data."""
        raw = json.dumps(data, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    async def execute(
        self,
        resource_key: str,
        *,
        cooldown_seconds: int,
        force: bool = False,
        actor_scope: str = "agent:mcp",
        payload_hash: str | None = None,
        require_dirty_hash: bool = False,
        runner: Callable[[dict[str, Any] | None], Awaitable[SyncOutcome]],
    ) -> dict[str, Any]:
        """Execute an external sync guarded by single-flight lock, cooldown/hash, and backoff."""
        self.assert_force_allowed(force, actor_scope)

        lock_key = f"oas:lock:sync:{resource_key}"
        async with self._bus.distributed_lock(lock_key, ttl_seconds=120, wait_timeout=30.0):
            async with self._uow_factory() as uow:
                state = await uow.sync_state.get_state(resource_key)

            now = utcnow()
            if not force and state is not None:
                last_status = str(state.get("last_status") or "never")
                next_eligible = state.get("next_eligible_at")
                if last_status == "ok":
                    if require_dirty_hash:
                        is_fresh = (
                            payload_hash is not None
                            and state.get("last_payload_hash") == payload_hash
                        )
                        skip_reason = "skipped_unchanged"
                    else:
                        is_fresh = (
                            cooldown_seconds > 0
                            and next_eligible is not None
                            and now < next_eligible
                        )
                        skip_reason = "cooldown_active"

                    if is_fresh:
                        async with self._uow_factory() as uow:
                            updated = await uow.sync_state.increment_calls_saved(resource_key)
                        calls_saved = int(updated.get("calls_saved_count") or 0)
                        SYNC_CALLS_SAVED_GAUGE.labels(resource_key=resource_key).set(calls_saved)
                        logger.info(
                            "sync_skipped_fresh",
                            resource_key=resource_key,
                            reason=skip_reason,
                            calls_saved=calls_saved,
                        )
                        return {
                            "status": "skipped_fresh",
                            "skipped": True,
                            "synced": False,
                            "cached": True,
                            "reason": skip_reason,
                            "resource_key": resource_key,
                            "last_synced_at": updated.get("last_synced_at"),
                            "next_sync_at": updated.get("next_eligible_at"),
                            "calls_saved_count": int(updated.get("calls_saved_count") or 0),
                        }

                elif last_status == "failed" and next_eligible is not None and now < next_eligible:
                    async with self._uow_factory() as uow:
                        updated = await uow.sync_state.increment_calls_saved(resource_key)
                    SYNC_CALLS_SAVED_GAUGE.labels(resource_key=resource_key).set(
                        int(updated.get("calls_saved_count") or 0)
                    )
                    logger.info(
                        "sync_skipped_backoff",
                        resource_key=resource_key,
                        next_eligible_at=str(next_eligible),
                    )
                    return {
                        "status": "skipped_backoff",
                        "skipped": True,
                        "synced": False,
                        "cached": True,
                        "reason": "failure_backoff",
                        "resource_key": resource_key,
                        "last_synced_at": updated.get("last_synced_at"),
                        "next_sync_at": updated.get("next_eligible_at"),
                        "last_error": updated.get("last_error"),
                        "calls_saved_count": int(updated.get("calls_saved_count") or 0),
                    }

            try:
                outcome = await runner(state)
            except (PolicyDeniedError, ValidationError, NotFoundError):
                raise
            except Exception as exc:
                async with self._uow_factory() as uow:
                    await uow.sync_state.mark_failure(
                        resource_key,
                        cooldown_seconds=cooldown_seconds,
                        error=str(exc),
                        backoff_seconds=self._failure_backoff_seconds,
                    )
                logger.warning(
                    "sync_failed_backoff_armed",
                    resource_key=resource_key,
                    backoff_seconds=self._failure_backoff_seconds,
                    error=str(exc),
                )
                raise

            if not outcome.record_state:
                return dict(outcome.payload)

            async with self._uow_factory() as uow:
                saved = await uow.sync_state.mark_success(
                    resource_key,
                    cooldown_seconds=cooldown_seconds,
                    last_etag=outcome.etag,
                    last_payload_hash=payload_hash,
                )

            return {
                **outcome.payload,
                "status": str(outcome.payload.get("status") or "ok"),
                "cached": False,
                "resource_key": resource_key,
                "last_synced_at": saved.get("last_synced_at"),
                "next_sync_at": saved.get("next_eligible_at"),
                "calls_saved_count": int(saved.get("calls_saved_count") or 0),
            }
