"""Repository for VaultCrypto-encrypted portal_credentials (strictly non-secret in list/get)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from oas.db.models import PortalCredential, utcnow
from oas.db.repositories.base import BaseRepository
from oas.domain.urls import canonical_domain


def _safe_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


class PortalCredentialRepository(BaseRepository):
    """CRUD and safe projection for portal_credentials."""

    async def get_by_id(self, cred_id: int) -> dict[str, Any] | None:
        row = await self.session.get(PortalCredential, cred_id)
        return self._model_to_safe_dict(row) if row is not None else None

    async def get_model(self, cred_id: int) -> PortalCredential | None:
        return await self.session.get(PortalCredential, cred_id)

    async def find_by_domain_and_email(
        self, domain: str, login_email: str
    ) -> dict[str, Any] | None:
        clean_dom = canonical_domain(domain)
        clean_email = login_email.strip().lower()
        stmt = select(PortalCredential).where(
            PortalCredential.domain == clean_dom,
            func.lower(PortalCredential.login_email) == clean_email,
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_safe_dict(row) if row is not None else None

    async def find_by_backlink_action_id(self, action_id: int) -> dict[str, Any] | None:
        stmt = (
            select(PortalCredential)
            .where(PortalCredential.backlink_action_id == action_id)
            .order_by(PortalCredential.updated_at.desc(), PortalCredential.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_safe_dict(row) if row is not None else None

    async def find_latest_model_for_domain(self, domain: str) -> PortalCredential | None:
        clean_dom = canonical_domain(domain)
        stmt = (
            select(PortalCredential)
            .where(PortalCredential.domain == clean_dom)
            .order_by(PortalCredential.updated_at.desc(), PortalCredential.id.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def upsert_credential(
        self,
        *,
        target_domain_id: int,
        domain: str,
        platform_name: str,
        portal_url: str,
        login_email: str,
        backlink_action_id: int | None = None,
        workspace_account_id: int | None = None,
        login_url: str | None = None,
        profile_url: str | None = None,
        auth_method: str = "email_otp",
        username: str | None = None,
        password_enc: bytes | None = None,
        recovery_notes_enc: bytes | None = None,
        extra_meta: dict[str, Any] | None = None,
        verification_status: str = "unverified",
        login_verified: bool | None = None,
        profile_url_verified: bool | None = None,
        backlink_verified: bool | None = None,
        verified_rel: str | None = None,
        verified_by: str | None = None,
        notes: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        clean_dom = canonical_domain(domain)
        clean_email = login_email.strip().lower()
        now = utcnow()
        existing = (
            await self.session.execute(
                select(PortalCredential).where(
                    PortalCredential.domain == clean_dom,
                    func.lower(PortalCredential.login_email) == clean_email,
                )
            )
        ).scalar_one_or_none()

        if existing is not None:
            if target_domain_id:
                existing.target_domain_id = target_domain_id
            if backlink_action_id is not None:
                existing.backlink_action_id = backlink_action_id
            if workspace_account_id is not None:
                existing.workspace_account_id = workspace_account_id
            if platform_name:
                existing.platform_name = platform_name[:120]
            if portal_url:
                existing.portal_url = portal_url
            if login_url is not None:
                existing.login_url = login_url
            if profile_url is not None:
                existing.profile_url = profile_url
            if auth_method:
                existing.auth_method = auth_method
            if username is not None:
                existing.username = username
            if password_enc is not None:
                existing.password_enc = password_enc
            if recovery_notes_enc is not None:
                existing.recovery_notes_enc = recovery_notes_enc
            if extra_meta is not None:
                merged_meta = {**_safe_json_dict(existing.extra_meta_json), **extra_meta}
                existing.extra_meta_json = json.dumps(merged_meta)
            if login_verified is not None:
                existing.login_verified = bool(login_verified)
            if profile_url_verified is not None:
                existing.profile_url_verified = bool(profile_url_verified)
            if backlink_verified is not None:
                existing.backlink_verified = bool(backlink_verified)
            if verified_rel is not None:
                existing.verified_rel = verified_rel
            if verified_by is not None:
                existing.verified_by = verified_by
                existing.verified_at = now
            if verification_status and (
                existing.verification_status == "unverified"
                or verification_status in {"manual_verified", "live_verified"}
            ):
                existing.verification_status = verification_status
            if notes is not None:
                existing.notes = notes
            existing.updated_at = now
            await self.session.flush()
            return self._model_to_safe_dict(existing), False

        model = PortalCredential(
            target_domain_id=target_domain_id,
            backlink_action_id=backlink_action_id,
            workspace_account_id=workspace_account_id,
            domain=clean_dom,
            platform_name=platform_name[:120],
            portal_url=portal_url,
            login_url=login_url,
            profile_url=profile_url,
            auth_method=auth_method,
            login_email=clean_email,
            username=username,
            password_enc=password_enc,
            recovery_notes_enc=recovery_notes_enc,
            extra_meta_json=json.dumps(extra_meta or {}),
            verification_status=verification_status,
            login_verified=bool(login_verified) if login_verified is not None else False,
            profile_url_verified=bool(profile_url_verified) if profile_url_verified is not None else False,
            backlink_verified=bool(backlink_verified) if backlink_verified is not None else False,
            verified_rel=verified_rel,
            verified_by=verified_by,
            verified_at=now if verified_by else None,
            notes=notes,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(model)
                await self.session.flush()
            return self._model_to_safe_dict(model), True
        except IntegrityError:
            found = (
                await self.session.execute(
                    select(PortalCredential).where(
                        PortalCredential.domain == clean_dom,
                        func.lower(PortalCredential.login_email) == clean_email,
                    )
                )
            ).scalar_one()
            return self._model_to_safe_dict(found), False

    async def list_filtered(
        self,
        *,
        verification_status: str | None = None,
        target_domain_id: int | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if verification_status and verification_status != "all":
            filters.append(PortalCredential.verification_status == verification_status)
        if target_domain_id is not None:
            filters.append(PortalCredential.target_domain_id == target_domain_id)
        if domain and domain.strip():
            filters.append(PortalCredential.domain == canonical_domain(domain))
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                PortalCredential.domain.ilike(term)
                | PortalCredential.platform_name.ilike(term)
                | PortalCredential.login_email.ilike(term)
                | PortalCredential.username.ilike(term)
                | PortalCredential.profile_url.ilike(term)
            )

        stmt = (
            select(PortalCredential)
            .where(*filters)
            .order_by(PortalCredential.updated_at.desc(), PortalCredential.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        total = int(
            (await self.session.execute(select(func.count(PortalCredential.id)).where(*filters))).scalar_one()
            or 0
        )
        return [self._model_to_safe_dict(r) for r in rows], total

    async def get_summary_counts(self) -> dict[str, int]:
        rows = (
            await self.session.execute(
                select(PortalCredential.verification_status, func.count(PortalCredential.id)).group_by(
                    PortalCredential.verification_status
                )
            )
        ).all()
        counts = {
            "total": 0,
            "unverified": 0,
            "manual_verified": 0,
            "live_verified": 0,
            "needs_attention": 0,
            "suspended": 0,
        }
        for status_val, cnt in rows:
            n = int(cnt)
            counts["total"] += n
            key = str(status_val)
            if key in counts:
                counts[key] += n
        return counts

    async def update_fields(self, cred_id: int, **fields: Any) -> dict[str, Any] | None:
        model = await self.session.get(PortalCredential, cred_id)
        if model is None:
            return None
        for key, value in fields.items():
            if hasattr(model, key):
                setattr(model, key, value)
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_safe_dict(model)

    async def delete_by_id(self, cred_id: int) -> bool:
        res = await self.session.execute(
            delete(PortalCredential).where(PortalCredential.id == cred_id)
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    @staticmethod
    def _model_to_safe_dict(model: PortalCredential) -> dict[str, Any]:
        """Serialize PortalCredential WITHOUT plaintext or ciphertext bytes."""
        data: dict[str, Any] = {}
        for col in PortalCredential.__table__.columns:
            if col.name in {"password_enc", "recovery_notes_enc"}:
                continue
            data[col.name] = getattr(model, col.name)
        has_pw = bool(model.password_enc)
        has_rec = bool(model.recovery_notes_enc)
        data["has_password"] = has_pw
        data["password_mask"] = "••••••••" if has_pw else None
        data["has_recovery_notes"] = has_rec
        data["extra_meta"] = _safe_json_dict(data.get("extra_meta_json"))
        return data
