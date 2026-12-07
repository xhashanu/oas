"""Repository for DB-backed dynamic runtime configuration."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from oas.config import DynamicConfigStore
from oas.db.models import SystemConfigEntry, utcnow
from oas.db.repositories.base import BaseRepository


class ConfigRepository(BaseRepository):
    """Persist and version mutable operational configuration in system_config."""

    async def get_all(self) -> tuple[dict[str, Any], int]:
        """Return merged defaults + DB entries and maximum config version."""
        stmt = select(SystemConfigEntry)
        rows = (await self.session.execute(stmt)).scalars().all()
        merged = DynamicConfigStore.defaults_dict()
        max_version = 1
        for row in rows:
            try:
                merged[row.key] = json.loads(row.value_json)
            except ValueError:
                continue
            if row.version > max_version:
                max_version = row.version
        return merged, max_version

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
