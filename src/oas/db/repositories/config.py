"""Repository for DB-backed dynamic runtime configuration."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from oas.config import DynamicConfigStore
from oas.db.models import SystemConfigEntry, utcnow
from oas.db.repositories.base import BaseRepository


class ConfigRepository(BaseRepository):
    """Persist and version mutable operational configuration and quota counters in system_config."""

    async def get_all(self) -> tuple[dict[str, Any], int]:
        """Return merged defaults + DB entries and maximum config version."""
        stmt = select(SystemConfigEntry)
        rows = (await self.session.execute(stmt)).scalars().all()
        merged = DynamicConfigStore.defaults_dict()
        max_version = 1
        for row in rows:
            if row.key.startswith("cse_quota:"):
                continue
            try:
                merged[row.key] = json.loads(row.value_json)
            except ValueError:
                continue
            if row.version > max_version:
                max_version = row.version
        return merged, max_version

    async def get_counter(self, key: str) -> int:
        """Read an integer counter stored in system_config (returns 0 if absent)."""
        row = await self.session.get(SystemConfigEntry, key)
        if row is None:
            return 0
        try:
            return max(0, int(json.loads(row.value_json)))
        except (ValueError, TypeError):
            return 0

    async def try_increment_quota(
        self,
        key: str,
        *,
        limit: int,
        amount: int = 1,
        actor_id: str = "system:quota",
    ) -> tuple[bool, int]:
        """Atomically reserve quota units via optimistic CAS; returns (allowed, new_or_current_used)."""
        for _ in range(6):
            row = await self.session.get(SystemConfigEntry, key)
            if row is None:
                if amount > limit:
                    return False, 0
                try:
                    async with self.session.begin_nested():
                        self.session.add(
                            SystemConfigEntry(
                                key=key,
                                value_json=json.dumps(amount),
                                version=0,
                                updated_by=actor_id,
                                updated_at=utcnow(),
                            )
                        )
                        await self.session.flush()
                    return True, amount
                except IntegrityError:
                    continue

            try:
                curr = max(0, int(json.loads(row.value_json)))
            except (ValueError, TypeError):
                curr = 0
            if curr + amount > limit:
                return False, curr

            stmt = (
                update(SystemConfigEntry)
                .where(
                    SystemConfigEntry.key == key,
                    SystemConfigEntry.value_json == row.value_json,
                )
                .values(
                    value_json=json.dumps(curr + amount),
                    updated_by=actor_id,
                    updated_at=utcnow(),
                )
                .returning(SystemConfigEntry.value_json)
            )
            updated_val = (await self.session.execute(stmt)).scalar_one_or_none()
            if updated_val is not None:
                return True, curr + amount
            self.session.expire(row)

        return False, await self.get_counter(key)

    async def force_exhaust_quota(
        self, key: str, *, limit: int, actor_id: str = "system:quota"
    ) -> int:
        """Fast-forward a daily quota counter to limit when upstream signals 429/quotaExceeded."""
        now = utcnow()
        row = await self.session.get(SystemConfigEntry, key)
        if row is None:
            self.session.add(
                SystemConfigEntry(
                    key=key,
                    value_json=json.dumps(limit),
                    version=0,
                    updated_by=actor_id,
                    updated_at=now,
                )
            )
            await self.session.flush()
            return limit
        try:
            curr = max(0, int(json.loads(row.value_json)))
        except (ValueError, TypeError):
            curr = 0
        new_val = max(curr, limit)
        row.value_json = json.dumps(new_val)
        row.updated_by = actor_id
        row.updated_at = now
        await self.session.flush()
        return new_val

    async def set_keys(self, updates: dict[str, Any], *, actor_id: str) -> int:
        """Upsert multiple config keys and bump version; returns new max version."""
        _, current_ver = await self.get_all()
        next_ver = current_ver + 1
        now = utcnow()
        for key, value in updates.items():
            serialized = json.dumps(value)
            existing = await self.session.get(SystemConfigEntry, key)
            if existing is None:
                self.session.add(
                    SystemConfigEntry(
                        key=key,
                        value_json=serialized,
                        version=next_ver,
                        updated_by=actor_id,
                        updated_at=now,
                    )
                )
            else:
                existing.value_json = serialized
                existing.version = next_ver
                existing.updated_by = actor_id
                existing.updated_at = now
        await self.session.flush()
        return next_ver
