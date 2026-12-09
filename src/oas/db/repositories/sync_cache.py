"""Repositories for server-side sync freshness state and TTL API response cache."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from oas.db.models import ApiResponseCache, SyncState, utcnow
from oas.db.repositories.base import BaseRepository


class SyncStateRepository(BaseRepository):
    """Persist sync cooldown windows, ETags, dirty payload hashes, and savings counters."""

    async def get_state(self, resource_key: str) -> dict[str, Any] | None:
        row = await self.session.get(SyncState, resource_key)
        return self._model_to_dict(row) if row is not None else None

    async def list_states(self) -> list[dict[str, Any]]:
        stmt = select(SyncState).order_by(SyncState.resource_key.asc())
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def _get_or_create(self, resource_key: str, *, cooldown_seconds: int) -> SyncState:
        row = await self.session.get(SyncState, resource_key)
        if row is not None:
            return row
        try:
            async with self.session.begin_nested():
                row = SyncState(
                    resource_key=resource_key,
                    cooldown_seconds=max(0, cooldown_seconds),
                    last_status="never",
                    calls_saved_count=0,
                    updated_at=utcnow(),
                )
                self.session.add(row)
                await self.session.flush()
                return row
        except IntegrityError:
            existing = await self.session.get(SyncState, resource_key)
            assert existing is not None
            return existing

    async def increment_calls_saved(self, resource_key: str) -> dict[str, Any]:
        row = await self._get_or_create(resource_key, cooldown_seconds=86400)
        row.calls_saved_count = int(row.calls_saved_count or 0) + 1
        row.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(row)

    async def mark_success(
        self,
        resource_key: str,
        *,
        cooldown_seconds: int,
        last_etag: str | None = None,
        last_payload_hash: str | None = None,
    ) -> dict[str, Any]:
        now = utcnow()
        row = await self._get_or_create(resource_key, cooldown_seconds=cooldown_seconds)
        row.cooldown_seconds = max(0, cooldown_seconds)
        row.last_synced_at = now
        row.next_eligible_at = now + timedelta(seconds=max(0, cooldown_seconds))
        row.last_status = "ok"
        if last_etag is not None:
            row.last_etag = last_etag[:255]
        if last_payload_hash is not None:
            row.last_payload_hash = last_payload_hash[:64]
        row.last_error = None
        row.updated_at = now
        await self.session.flush()
        return self._model_to_dict(row)

    async def mark_failure(
        self,
        resource_key: str,
        *,
        cooldown_seconds: int,
        error: str,
        backoff_seconds: int = 900,
    ) -> dict[str, Any]:
        now = utcnow()
        row = await self._get_or_create(resource_key, cooldown_seconds=cooldown_seconds)
        row.cooldown_seconds = max(0, cooldown_seconds)
        row.next_eligible_at = now + timedelta(seconds=max(0, backoff_seconds))
        row.last_status = "failed"
        row.last_error = error[:1000]
        row.updated_at = now
        await self.session.flush()
        return self._model_to_dict(row)

    @staticmethod
    def _model_to_dict(model: SyncState) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in SyncState.__table__.columns}


class ApiCacheRepository(BaseRepository):
    """DB-backed JSON response cache with lazy expiration and prefix invalidation."""

    async def get(self, cache_key: str) -> Any | None:
        row = await self.session.get(ApiResponseCache, cache_key)
        if row is None:
            return None
        if row.expires_at <= utcnow():
            await self.session.delete(row)
            await self.session.flush()
            return None
        try:
            return json.loads(row.payload_json)
        except ValueError:
            await self.session.delete(row)
            await self.session.flush()
            return None

    async def set(
        self,
        cache_key: str,
        *,
        namespace: str,
        payload: Any,
        ttl_seconds: int,
    ) -> None:
        if ttl_seconds <= 0:
            return
        now = utcnow()
        expires_at = now + timedelta(seconds=ttl_seconds)
        serialized = json.dumps(payload, default=str)

        existing = await self.session.get(ApiResponseCache, cache_key)
        if existing is None:
            try:
                async with self.session.begin_nested():
                    self.session.add(
                        ApiResponseCache(
                            cache_key=cache_key[:255],
                            namespace=namespace[:60],
                            payload_json=serialized,
                            expires_at=expires_at,
                            created_at=now,
                        )
                    )
                    await self.session.flush()
                    return
            except IntegrityError:
                existing = await self.session.get(ApiResponseCache, cache_key)

        assert existing is not None
        existing.namespace = namespace[:60]
        existing.payload_json = serialized
        existing.expires_at = expires_at
        existing.created_at = now
        await self.session.flush()

    async def delete(self, cache_key: str) -> int:
        stmt = delete(ApiResponseCache).where(ApiResponseCache.cache_key == cache_key)
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def delete_by_prefix(self, prefix: str) -> int:
        stmt = delete(ApiResponseCache).where(ApiResponseCache.cache_key.startswith(prefix))
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def purge_expired(self) -> int:
        stmt = delete(ApiResponseCache).where(ApiResponseCache.expires_at <= utcnow())
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)
