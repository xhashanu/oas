"""Repository for DB-backed dynamic runtime configuration."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from oas.config import DynamicConfigStore
from oas.db.models import SystemConfigEntry, utcnow
from oas.db.repositories.base import BaseRepository

_DEPRECATED_CONFIG_KEYS = frozenset(
    {
        "browser_use_mode",
        "browser_use_llm_provider",
        "browser_use_llm_model",
        "browser_use_unlimited",
        "browser_use_vision_enabled",
        "browser_use_non_captcha_max_retries",
        "browser_use_session_ttl_hours",
        "brand_profile_daily_limit",
        "directory_daily_limit",
        "contact_form_daily_limit",
        "github_pr_daily_limit",
        "listicle_daily_limit",
    }
)


class ConfigRepository(BaseRepository):
    """Persist and version mutable operational configuration and quota counters in system_config."""

    async def get_all(self) -> tuple[dict[str, Any], int]:
        """Return merged defaults + DB entries and maximum config version."""
        stmt = select(SystemConfigEntry)
        rows = (await self.session.execute(stmt)).scalars().all()
        merged = DynamicConfigStore.defaults_dict()
        max_version = 1
        for row in rows:
            if row.key in _DEPRECATED_CONFIG_KEYS or row.key.startswith(
                (
                    "cse_quota:",
                    "gsc_inspect_quota:",
                    "google_ads_quota:",
                    "google_indexing_quota:",
                    "email_verify_api_quota:",
                    "pagespeed_v5_quota:",
                    "browser_use_quota:",
                    "backlink_funnel:",
                    "backlink_funnel_quota:",
                    "backlinks:",
                    "hermes:",
                    "browser_proxy:",
                    "shared_browser:",
                )
            ):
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

    async def consume_daily_quota(
        self,
        prefix: str,
        day_str: str,
        *,
        limit: int,
        amount: int = 1,
        actor_id: str = "system:quota",
    ) -> tuple[bool, int]:
        """Atomically reserve daily quota under `<prefix>_quota:<day_str>`."""
        key = f"{prefix}_quota:{day_str}"
        return await self.try_increment_quota(
            key, limit=limit, amount=amount, actor_id=actor_id
        )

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

    async def get_hermes_last_seen(self) -> datetime | None:
        """Read passive last_hermes_mcp_at timestamp stored in system_config."""
        row = await self.session.get(SystemConfigEntry, "hermes:last_mcp_at")
        if row is None:
            return None
        try:
            raw = json.loads(row.value_json)
            if isinstance(raw, str) and raw.strip():
                return datetime.fromisoformat(raw.strip()).replace(tzinfo=None)
        except ValueError:
            return None
        return None

    async def touch_hermes_last_seen(
        self,
        *,
        now: datetime | None = None,
        throttle_seconds: int = 60,
        actor_id: str = "mcp:hermes",
    ) -> datetime:
        """Record passive Hermes MCP heartbeat with write throttling."""
        ts = (now or utcnow()).replace(tzinfo=None)
        key = "hermes:last_mcp_at"
        row = await self.session.get(SystemConfigEntry, key)
        if row is not None:
            existing_dt = await self.get_hermes_last_seen()
            if (
                existing_dt is not None
                and throttle_seconds > 0
                and (ts - existing_dt).total_seconds() < throttle_seconds
            ):
                return existing_dt
            row.value_json = json.dumps(ts.isoformat())
            row.updated_by = actor_id
            row.updated_at = ts
            await self.session.flush()
            return ts

        try:
            async with self.session.begin_nested():
                self.session.add(
                    SystemConfigEntry(
                        key=key,
                        value_json=json.dumps(ts.isoformat()),
                        version=0,
                        updated_by=actor_id,
                        updated_at=ts,
                    )
                )
                await self.session.flush()
            return ts
        except IntegrityError:
            existing = await self.session.get(SystemConfigEntry, key)
            if existing is not None:
                existing.value_json = json.dumps(ts.isoformat())
                existing.updated_by = actor_id
                existing.updated_at = ts
                await self.session.flush()
            return ts

    async def get_json(self, key: str, default: Any = None) -> Any:
        """Read an arbitrary JSON document stored in system_config."""
        row = await self.session.get(SystemConfigEntry, key)
        if row is None:
            return default
        try:
            return json.loads(row.value_json)
        except ValueError:
            return default

    async def set_json(self, key: str, value: Any, *, actor_id: str) -> None:
        """Persist a non-RuntimeConfig JSON document in system_config without bumping config version."""
        now = utcnow()
        serialized = json.dumps(value)
        row = await self.session.get(SystemConfigEntry, key)
        if row is None:
            self.session.add(
                SystemConfigEntry(
                    key=key,
                    value_json=serialized,
                    version=0,
                    updated_by=actor_id,
                    updated_at=now,
                )
            )
        else:
            row.value_json = serialized
            row.updated_by = actor_id
            row.updated_at = now
        await self.session.flush()

    async def mutate_json_atomic(
        self,
        key: str,
        mutator: Callable[[Any], Any],
        *,
        default: Any = None,
        actor_id: str = "system:atomic",
    ) -> Any:
        """Atomically read-modify-write a JSON document in system_config via version CAS."""
        bind = self.session.get_bind()
        is_pg = bind is not None and bind.dialect.name == "postgresql"

        for attempt in range(12):
            now = utcnow()
            stmt = select(SystemConfigEntry).where(SystemConfigEntry.key == key)
            if is_pg:
                stmt = stmt.with_for_update()
            row = (await self.session.execute(stmt)).scalar_one_or_none()
            if row is None:
                base_val = copy.deepcopy(default)
                new_val = mutator(base_val)
                serialized = json.dumps(new_val)
                try:
                    async with self.session.begin_nested():
                        self.session.add(
                            SystemConfigEntry(
                                key=key,
                                value_json=serialized,
                                version=1,
                                updated_by=actor_id,
                                updated_at=now,
                            )
                        )
                        await self.session.flush()
                    return new_val
                except IntegrityError:
                    await asyncio.sleep(0.005 * (attempt + 1))
                    continue

            expected_ver = int(row.version)
            try:
                current_val = json.loads(row.value_json)
            except ValueError:
                current_val = copy.deepcopy(default)
            new_val = mutator(copy.deepcopy(current_val))
            serialized = json.dumps(new_val)
            upd = (
                update(SystemConfigEntry)
                .where(
                    SystemConfigEntry.key == key,
                    SystemConfigEntry.version == expected_ver,
                )
                .values(
                    value_json=serialized,
                    version=expected_ver + 1,
                    updated_by=actor_id,
                    updated_at=now,
                )
                .returning(SystemConfigEntry.key)
            )
            matched_key = (await self.session.execute(upd)).scalar_one_or_none()
            if matched_key is not None:
                return new_val
            self.session.expire(row)
            await asyncio.sleep(0.005 * (attempt + 1))

        raise RuntimeError(f"Failed to atomically update system_config key '{key}' after retries")
