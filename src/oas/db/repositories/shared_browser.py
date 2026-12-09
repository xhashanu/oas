"""Repository for single-row exclusive human/bot lease on the shared persistent browser."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError

from oas.db.models import SharedBrowserLease, utcnow
from oas.db.repositories.base import BaseRepository


class SharedBrowserLeaseRepository(BaseRepository):
    """Atomic DB-backed lease state for shared_browser_lease (id=1)."""

    async def _ensure_row(self) -> SharedBrowserLease:
        row = await self.session.get(SharedBrowserLease, 1)
        if row is not None:
            return row
        try:
            async with self.session.begin_nested():
                row = SharedBrowserLease(id=1, lease_state="idle", cancel_requested=False, updated_at=utcnow())
                self.session.add(row)
                await self.session.flush()
            return row
        except IntegrityError:
            existing = await self.session.get(SharedBrowserLease, 1)
            assert existing is not None
            return existing

    async def get_state(self, *, auto_reclaim: bool = True) -> dict[str, Any]:
        row = await self._ensure_row()
        now = utcnow()
        if (
            auto_reclaim
            and row.lease_state != "idle"
            and row.expires_at is not None
            and row.expires_at.replace(tzinfo=None) <= now.replace(tzinfo=None)
        ):
            stmt = (
                update(SharedBrowserLease)
                .where(
                    SharedBrowserLease.id == 1,
                    SharedBrowserLease.lease_state == row.lease_state,
                    SharedBrowserLease.expires_at <= now,
                )
                .values(
                    lease_state="idle",
                    holder_id=None,
                    action_id=None,
                    cancel_requested=False,
                    expires_at=None,
                    updated_at=now,
                )
                .returning(SharedBrowserLease)
            )
            reclaimed = (await self.session.execute(stmt)).scalar_one_or_none()
            if reclaimed is not None:
                row = reclaimed
        return self._model_to_dict(row)

    async def try_acquire(
        self,
        *,
        lease_state: str,
        holder_id: str,
        ttl_seconds: int,
        action_id: int | None = None,
        current_url: str | None = None,
        active_tab_id: str | None = None,
        force: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        await self._ensure_row()
        now = utcnow()
        expires_at = now + timedelta(seconds=max(10, int(ttl_seconds)))

        values: dict[str, Any] = {
            "lease_state": lease_state,
            "holder_id": holder_id,
            "action_id": action_id,
            "cancel_requested": False,
            "last_heartbeat_at": now,
            "expires_at": expires_at,
            "updated_at": now,
        }
        if current_url is not None:
            values["current_url"] = current_url
        if active_tab_id is not None:
            values["active_tab_id"] = active_tab_id

        if force:
            stmt = (
                update(SharedBrowserLease)
                .where(SharedBrowserLease.id == 1)
                .values(**values)
                .returning(SharedBrowserLease)
            )
        else:
            stmt = (
                update(SharedBrowserLease)
                .where(
                    SharedBrowserLease.id == 1,
                    or_(
                        SharedBrowserLease.lease_state == "idle",
                        SharedBrowserLease.holder_id == holder_id,
                        SharedBrowserLease.expires_at.is_(None),
                        SharedBrowserLease.expires_at <= now,
                    ),
                )
                .values(**values)
                .returning(SharedBrowserLease)
            )

        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is not None:
            return True, self._model_to_dict(row)
        return False, await self.get_state(auto_reclaim=False)

    async def heartbeat(
        self,
        holder_id: str,
        *,
        ttl_seconds: int,
        current_url: str | None = None,
        active_tab_id: str | None = None,
    ) -> dict[str, Any] | None:
        now = utcnow()
        expires_at = now + timedelta(seconds=max(10, int(ttl_seconds)))
        values: dict[str, Any] = {
            "last_heartbeat_at": now,
            "expires_at": expires_at,
            "updated_at": now,
        }
        if current_url is not None:
            values["current_url"] = current_url
        if active_tab_id is not None:
            values["active_tab_id"] = active_tab_id

        stmt = (
            update(SharedBrowserLease)
            .where(
                SharedBrowserLease.id == 1,
                SharedBrowserLease.holder_id == holder_id,
                SharedBrowserLease.lease_state != "idle",
            )
            .values(**values)
            .returning(SharedBrowserLease)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def request_cancel(self, *, action_id: int | None = None) -> dict[str, Any]:
        await self._ensure_row()
        now = utcnow()
        cond = [SharedBrowserLease.id == 1, SharedBrowserLease.lease_state == "bot_control"]
        if action_id is not None:
            cond.append(SharedBrowserLease.action_id == action_id)
        stmt = (
            update(SharedBrowserLease)
            .where(*cond)
            .values(cancel_requested=True, updated_at=now)
            .returning(SharedBrowserLease)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is not None:
            return self._model_to_dict(row)
        return await self.get_state(auto_reclaim=False)

    async def release(self, holder_id: str | None = None, *, force: bool = False) -> dict[str, Any]:
        await self._ensure_row()
        now = utcnow()
        cond = [SharedBrowserLease.id == 1]
        if not force and holder_id is not None:
            cond.append(SharedBrowserLease.holder_id == holder_id)
        stmt = (
            update(SharedBrowserLease)
            .where(*cond)
            .values(
                lease_state="idle",
                holder_id=None,
                action_id=None,
                cancel_requested=False,
                expires_at=None,
                updated_at=now,
            )
            .returning(SharedBrowserLease)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is not None:
            return self._model_to_dict(row)
        return await self.get_state(auto_reclaim=False)

    @staticmethod
    def _model_to_dict(model: SharedBrowserLease) -> dict[str, Any]:
        data: dict[str, Any] = {
            col.name: getattr(model, col.name) for col in SharedBrowserLease.__table__.columns
        }
        return data
