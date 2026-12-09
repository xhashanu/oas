"""Repositories for Google Workspace accounts and OAuth PKCE state."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update

from oas.db.models import OAuthState, WorkspaceAccount, WorkspaceSyncBinding, utcnow
from oas.db.repositories.base import BaseRepository


class WorkspaceAccountRepository(BaseRepository):
    """CRUD and token/history persistence for workspace_accounts."""

    async def get_by_id(self, account_id: int) -> WorkspaceAccount | None:
        return await self.session.get(WorkspaceAccount, account_id)

    async def get_by_label(self, label: str) -> WorkspaceAccount | None:
        stmt = select(WorkspaceAccount).where(WorkspaceAccount.label == label)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_by_email(self, email: str) -> WorkspaceAccount | None:
        stmt = select(WorkspaceAccount).where(
            WorkspaceAccount.email_address == email.strip().lower()
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_all(self) -> list[WorkspaceAccount]:
        stmt = select(WorkspaceAccount).order_by(WorkspaceAccount.id.asc())
        return list((await self.session.execute(stmt)).scalars().all())

    async def list_active_syncable(self) -> list[WorkspaceAccount]:
        stmt = select(WorkspaceAccount).where(WorkspaceAccount.status == "active")
        return list((await self.session.execute(stmt)).scalars().all())

    async def create(self, account: WorkspaceAccount) -> WorkspaceAccount:
        self.session.add(account)
        await self.session.flush()
        return account

    async def update_fields(self, account_id: int, **values: Any) -> WorkspaceAccount | None:
        values["updated_at"] = utcnow()
        stmt = (
            update(WorkspaceAccount)
            .where(WorkspaceAccount.id == account_id)
            .values(**values)
            .returning(WorkspaceAccount)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def delete_account(self, account_id: int) -> bool:
        stmt = delete(WorkspaceAccount).where(WorkspaceAccount.id == account_id)
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0) > 0


class OAuthStateRepository(BaseRepository):
    """Single-use PKCE/CSRF state storage for Google OAuth callbacks."""

    async def create_state(
        self,
        *,
        state: str,
        workspace_account_id: int,
        code_verifier: str,
        created_by: str,
        expires_at: datetime,
    ) -> OAuthState:
        row = OAuthState(
            state=state,
            workspace_account_id=workspace_account_id,
            code_verifier=code_verifier,
            created_by=created_by,
            expires_at=expires_at,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def consume_state(self, state: str) -> dict[str, Any] | None:
        """Atomically delete and return an unexpired OAuth state record."""
        stmt = (
            delete(OAuthState)
            .where(OAuthState.state == state, OAuthState.expires_at >= utcnow())
            .returning(
                OAuthState.state,
                OAuthState.workspace_account_id,
                OAuthState.code_verifier,
                OAuthState.created_by,
                OAuthState.expires_at,
            )
        )
        row = (await self.session.execute(stmt)).mappings().first()
        return dict(row) if row is not None else None

    async def purge_expired(self) -> int:
        stmt = delete(OAuthState).where(OAuthState.expires_at < utcnow())
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def delete_for_account(self, account_id: int) -> int:
        stmt = delete(OAuthState).where(OAuthState.workspace_account_id == account_id)
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)


class WorkspaceSyncBindingRepository(BaseRepository):
    """CRUD and sync status tracking for multi-property workspace_sync_bindings."""

    async def get_by_id(self, binding_id: int) -> dict[str, Any] | None:
        row = await self.session.get(WorkspaceSyncBinding, binding_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_type(
        self, binding_type: str, *, property_key: str | None = None
    ) -> dict[str, Any] | None:
        stmt = select(WorkspaceSyncBinding).where(
            WorkspaceSyncBinding.binding_type == binding_type
        )
        if property_key is not None:
            stmt = stmt.where(WorkspaceSyncBinding.property_key == property_key.strip())
        else:
            stmt = stmt.order_by(
                WorkspaceSyncBinding.is_primary.desc(),
                WorkspaceSyncBinding.id.asc(),
            ).limit(1)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def list_by_type(self, binding_type: str) -> list[dict[str, Any]]:
        stmt = (
            select(WorkspaceSyncBinding)
            .where(WorkspaceSyncBinding.binding_type == binding_type)
            .order_by(WorkspaceSyncBinding.is_primary.desc(), WorkspaceSyncBinding.id.asc())
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_all(self) -> list[dict[str, Any]]:
        stmt = select(WorkspaceSyncBinding).order_by(
            WorkspaceSyncBinding.binding_type.asc(),
            WorkspaceSyncBinding.is_primary.desc(),
            WorkspaceSyncBinding.id.asc(),
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def upsert_binding(
        self,
        *,
        binding_type: str,
        workspace_account_id: int,
        external_id: str,
        property_key: str = "default",
        is_primary: bool = True,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_prop = property_key.strip() or "default"
        now = utcnow()
        if is_primary:
            await self.session.execute(
                update(WorkspaceSyncBinding)
                .where(
                    WorkspaceSyncBinding.binding_type == binding_type,
                    WorkspaceSyncBinding.property_key != clean_prop,
                )
                .values(is_primary=False, updated_at=now)
            )

        existing = (
            await self.session.execute(
                select(WorkspaceSyncBinding).where(
                    WorkspaceSyncBinding.binding_type == binding_type,
                    WorkspaceSyncBinding.property_key == clean_prop,
                )
            )
        ).scalar_one_or_none()
        serialized_cfg = json.dumps(config or {}, default=str)
        if existing is None:
            row = WorkspaceSyncBinding(
                binding_type=binding_type,
                property_key=clean_prop,
                is_primary=is_primary,
                workspace_account_id=workspace_account_id,
                external_id=external_id.strip(),
                config_json=serialized_cfg,
                updated_at=now,
            )
            self.session.add(row)
            await self.session.flush()
            return self._model_to_dict(row)

        existing.workspace_account_id = workspace_account_id
        existing.external_id = external_id.strip()
        existing.is_primary = is_primary
        if config is not None:
            existing.config_json = serialized_cfg
        existing.last_error = None
        existing.updated_at = now
        await self.session.flush()
        return self._model_to_dict(existing)

    async def update_config_json(
        self, binding_id: int, config: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = await self.session.get(WorkspaceSyncBinding, binding_id)
        if row is None:
            return None
        row.config_json = json.dumps(config, default=str)
        row.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(row)

    async def mark_sync_result(
        self,
        binding_type: str,
        *,
        property_key: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        stmt = select(WorkspaceSyncBinding).where(
            WorkspaceSyncBinding.binding_type == binding_type
        )
        if property_key is not None:
            stmt = stmt.where(WorkspaceSyncBinding.property_key == property_key.strip())
        else:
            stmt = stmt.order_by(
                WorkspaceSyncBinding.is_primary.desc(),
                WorkspaceSyncBinding.id.asc(),
            ).limit(1)
        existing = (await self.session.execute(stmt)).scalar_one_or_none()
        if existing is None:
            return None
        now = utcnow()
        if error is None:
            existing.last_synced_at = now
            existing.last_error = None
        else:
            existing.last_error = error[:1000]
        existing.updated_at = now
        await self.session.flush()
        return self._model_to_dict(existing)

    async def delete_by_id(self, binding_id: int) -> bool:
        stmt = delete(WorkspaceSyncBinding).where(WorkspaceSyncBinding.id == binding_id)
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def delete_for_account(self, account_id: int) -> int:
        stmt = delete(WorkspaceSyncBinding).where(
            WorkspaceSyncBinding.workspace_account_id == account_id
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    @staticmethod
    def _model_to_dict(model: WorkspaceSyncBinding) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in WorkspaceSyncBinding.__table__.columns}
