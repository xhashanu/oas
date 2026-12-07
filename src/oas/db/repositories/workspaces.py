"""Repositories for Google Workspace accounts and OAuth PKCE state."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update

from oas.db.models import OAuthState, WorkspaceAccount, utcnow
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
