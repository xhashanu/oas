"""Repository for multi-funnel backlink acquisition actions."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from oas.db.models import BacklinkAction, BacklinkBrowserSession, utcnow
from oas.db.repositories.base import BaseRepository
from oas.domain.enums import BacklinkActionStatus, BacklinkFunnel


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


class BacklinkActionRepository(BaseRepository):
    """Typed CRUD, deduplication, verification scheduling, and analytics for backlink_actions."""

    async def get_by_id(self, action_id: int) -> dict[str, Any] | None:
        model = await self.session.get(BacklinkAction, action_id)
        return self._model_to_dict(model) if model is not None else None

    async def find_by_funnel_canonical(
        self, funnel: str, canonical_url_key: str
    ) -> dict[str, Any] | None:
        stmt = select(BacklinkAction).where(
            BacklinkAction.funnel == funnel,
            BacklinkAction.canonical_url_key == canonical_url_key,
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def create_or_get(
        self,
        *,
        funnel: str,
        action_type: str,
        target_url: str,
        canonical_url_key: str,
        target_domain: str,
        target_domain_id: int | None = None,
        prospect_id: int | None = None,
        status: str = BacklinkActionStatus.DISCOVERED.value,
        payload: dict[str, Any] | None = None,
        execution_log: list[dict[str, Any]] | None = None,
        rel_attribute: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        existing = await self.find_by_funnel_canonical(funnel, canonical_url_key)
        if existing is not None:
            if target_domain_id is not None and existing.get("target_domain_id") is None:
                updated = await self.update_fields(int(existing["id"]), target_domain_id=target_domain_id)
                if updated is not None:
                    existing = updated
            return existing, False

        now = utcnow()
        model = BacklinkAction(
            target_domain_id=target_domain_id,
            prospect_id=prospect_id,
            funnel=funnel,
            action_type=action_type,
            target_url=target_url,
            canonical_url_key=canonical_url_key,
            target_domain=target_domain,
            status=status,
            payload_json=json.dumps(payload or {}),
            execution_log_json=json.dumps(execution_log or []),
            rel_attribute=rel_attribute,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(model)
                await self.session.flush()
            return self._model_to_dict(model), True
        except IntegrityError:
            existing_after = await self.find_by_funnel_canonical(funnel, canonical_url_key)
            if existing_after is None:
                raise
            return existing_after, False

    async def update_fields(self, action_id: int, **fields: Any) -> dict[str, Any] | None:
        model = await self.session.get(BacklinkAction, action_id)
        if model is None:
            return None
        for key, value in fields.items():
            if hasattr(model, key):
                setattr(model, key, value)
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(model)

    async def append_log(
        self, action_id: int, entry: dict[str, Any]
    ) -> dict[str, Any] | None:
        model = await self.session.get(BacklinkAction, action_id)
        if model is None:
            return None
        log_entries = _safe_json_loads(model.execution_log_json, [])
        if not isinstance(log_entries, list):
            log_entries = []
        log_entries.append({"ts": utcnow().isoformat(), **entry})
        model.execution_log_json = json.dumps(log_entries[-100:])
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(model)

    async def list_filtered(
        self,
        *,
        funnel: str | None = None,
        status: str | None = None,
        action_type: str | None = None,
        rel_attribute: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if funnel and funnel != "all":
            filters.append(BacklinkAction.funnel == funnel)
        if status and status != "all":
            filters.append(BacklinkAction.status == status)
        if action_type and action_type != "all":
            filters.append(BacklinkAction.action_type == action_type)
        if rel_attribute and rel_attribute != "all":
            filters.append(BacklinkAction.rel_attribute == rel_attribute)
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                BacklinkAction.target_domain.ilike(term)
                | BacklinkAction.target_url.ilike(term)
                | BacklinkAction.result_url.ilike(term)
                | BacklinkAction.needs_human_reason.ilike(term)
            )

        stmt = (
            select(BacklinkAction)
            .where(*filters)
            .order_by(BacklinkAction.updated_at.desc(), BacklinkAction.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())

        count_stmt = select(func.count(BacklinkAction.id)).where(*filters)
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def list_by_target_domain(
        self, domain_id: int, domain: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        clean = domain.strip().lower()
        stmt = (
            select(BacklinkAction)
            .where(
                (BacklinkAction.target_domain_id == domain_id)
                | (func.lower(BacklinkAction.target_domain) == clean)
            )
            .order_by(BacklinkAction.updated_at.desc(), BacklinkAction.id.desc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def list_due_link_checks(
        self,
        now: datetime | None = None,
        *,
        overdue_grace_hours: int = 6,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        ref_now = (now or utcnow()).replace(tzinfo=None)
        overdue_cutoff = ref_now - timedelta(hours=max(0, overdue_grace_hours))
        legacy_cutoff = ref_now - timedelta(days=3)
        stmt = (
            select(BacklinkAction)
            .where(
                BacklinkAction.status.in_(
                    [
                        BacklinkActionStatus.SUBMITTED.value,
                        BacklinkActionStatus.VERIFIED_LIVE.value,
                    ]
                ),
                or_(
                    and_(
                        BacklinkAction.link_next_check_at.is_not(None),
                        BacklinkAction.link_next_check_at <= overdue_cutoff,
                    ),
                    and_(
                        BacklinkAction.link_next_check_at.is_(None),
                        BacklinkAction.verified_at.is_(None),
                        BacklinkAction.submitted_at.is_not(None),
                        BacklinkAction.submitted_at <= legacy_cutoff,
                    ),
                ),
            )
            .order_by(BacklinkAction.link_next_check_at.asc(), BacklinkAction.id.asc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def get_stats(self) -> dict[str, Any]:
        stmt = select(
            BacklinkAction.funnel,
            BacklinkAction.status,
            BacklinkAction.rel_attribute,
            func.count(BacklinkAction.id),
            func.coalesce(func.sum(BacklinkAction.cost_usd), 0.0),
            func.coalesce(func.sum(BacklinkAction.steps_taken), 0),
        ).group_by(
            BacklinkAction.funnel,
            BacklinkAction.status,
            BacklinkAction.rel_attribute,
        )
        rows = (await self.session.execute(stmt)).all()

        by_funnel: dict[str, dict[str, Any]] = {}
        for fn in BacklinkFunnel:
            by_funnel[fn.value] = {
                "funnel": fn.value,
                "total": 0,
                "discovered": 0,
                "pending_approval": 0,
                "approved": 0,
                "needs_human_action": 0,
                "submitted": 0,
                "verified_live": 0,
                "rejected": 0,
                "failed": 0,
                "dofollow": 0,
                "nofollow": 0,
                "canonical": 0,
                "cost_usd": 0.0,
                "steps_taken": 0,
            }

        totals = {
            "total": 0,
            "pending_approval": 0,
            "needs_human_action": 0,
            "submitted": 0,
            "verified_live": 0,
            "failed": 0,
            "dofollow": 0,
            "nofollow": 0,
            "canonical": 0,
            "cost_usd": 0.0,
            "steps_taken": 0,
        }

        for funnel_val, status_val, rel_val, count_val, cost_val, steps_val in rows:
            cnt = int(count_val or 0)
            cost = float(cost_val or 0.0)
            steps = int(steps_val or 0)
            bucket = by_funnel.setdefault(
                str(funnel_val),
                {
                    "funnel": str(funnel_val),
                    "total": 0,
                    "discovered": 0,
                    "pending_approval": 0,
                    "approved": 0,
                    "needs_human_action": 0,
                    "submitted": 0,
                    "verified_live": 0,
                    "rejected": 0,
                    "failed": 0,
                    "dofollow": 0,
                    "nofollow": 0,
                    "canonical": 0,
                    "cost_usd": 0.0,
                    "steps_taken": 0,
                },
            )
            bucket["total"] += cnt
            bucket["cost_usd"] = round(float(bucket["cost_usd"]) + cost, 6)
            bucket["steps_taken"] += steps
            if str(status_val) in bucket:
                bucket[str(status_val)] += cnt

            totals["total"] += cnt
            totals["cost_usd"] = round(float(totals["cost_usd"]) + cost, 6)
            totals["steps_taken"] += steps
            if str(status_val) in totals:
                totals[str(status_val)] += cnt

            if str(status_val) == BacklinkActionStatus.VERIFIED_LIVE.value:
                rel_key = str(rel_val or "dofollow").lower()
                if rel_key in {"dofollow", "live"}:
                    bucket["dofollow"] += cnt
                    totals["dofollow"] += cnt
                elif rel_key == "nofollow":
                    bucket["nofollow"] += cnt
                    totals["nofollow"] += cnt
                elif rel_key == "canonical":
                    bucket["canonical"] += cnt
                    totals["canonical"] += cnt

        return {
            "totals": totals,
            "attention_count": totals["pending_approval"] + totals["needs_human_action"],
            "by_funnel": list(by_funnel.values()),
        }

    async def delete_by_id(self, action_id: int) -> bool:
        res = await self.session.execute(
            delete(BacklinkAction).where(BacklinkAction.id == action_id)
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def count_submitted_since(
        self,
        *,
        since: datetime,
        funnels: tuple[str, ...] | None = None,
    ) -> int:
        filters: list[Any] = [
            BacklinkAction.submitted_at.is_not(None),
            BacklinkAction.submitted_at >= since,
        ]
        if funnels:
            filters.append(BacklinkAction.funnel.in_(funnels))
        stmt = select(func.count(BacklinkAction.id)).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def list_canonical_keys_for_funnel(self, funnel: str) -> set[str]:
        """Return all existing canonical_url_key values for the given funnel."""
        stmt = select(BacklinkAction.canonical_url_key).where(BacklinkAction.funnel == funnel)
        rows = (await self.session.execute(stmt)).scalars().all()
        return {str(r) for r in rows if r}

    async def count_domain_submitted_since(self, domain: str, *, since: datetime) -> int:
        """Count non-rejected submissions to target_domain since the cutoff timestamp."""
        clean = domain.strip().lower()
        if not clean:
            return 0
        stmt = select(func.count(BacklinkAction.id)).where(
            func.lower(BacklinkAction.target_domain) == clean,
            BacklinkAction.status.in_(
                [
                    BacklinkActionStatus.SUBMITTED.value,
                    BacklinkActionStatus.VERIFIED_LIVE.value,
                ]
            ),
            BacklinkAction.submitted_at.is_not(None),
            BacklinkAction.submitted_at >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def list_pending_moderation_fair(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """List submitted/verified actions needing moderation check, oldest-checked first."""
        stmt = (
            select(BacklinkAction)
            .where(
                BacklinkAction.status.in_(
                    [
                        BacklinkActionStatus.SUBMITTED.value,
                        BacklinkActionStatus.VERIFIED_LIVE.value,
                    ]
                ),
                or_(
                    BacklinkAction.funnel_check_status.is_(None),
                    BacklinkAction.funnel_check_status == "pending_moderation",
                ),
            )
            .order_by(
                BacklinkAction.funnel_checked_at.asc().nulls_first(),
                BacklinkAction.submitted_at.asc().nulls_first(),
                BacklinkAction.id.asc(),
            )
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def get_scoreboard_metrics(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Aggregate 24h/7d/30d backlink pipeline scoreboard metrics."""
        ref_now = (now or utcnow()).replace(tzinfo=None)
        stmt = select(BacklinkAction)
        rows = list((await self.session.execute(stmt)).scalars().all())

        def _window_stats(days: int | None, hours: int | None = None) -> dict[str, Any]:
            cutoff = (
                ref_now - timedelta(hours=hours)
                if hours is not None
                else ref_now - timedelta(days=days or 7)
            )
            discovered = 0
            preflight_passed = 0
            submitted = 0
            verified_live = 0
            dofollow = 0
            nofollow = 0
            canonical = 0
            link_lost = 0
            domains: set[str] = set()
            cost_usd = 0.0

            for r in rows:
                created_at = r.created_at.replace(tzinfo=None) if r.created_at else None
                sub_at = r.submitted_at.replace(tzinfo=None) if r.submitted_at else None
                ver_at = r.verified_at.replace(tzinfo=None) if r.verified_at else None
                if created_at and created_at >= cutoff:
                    discovered += 1
                    if r.funnel_check_status == "preflight_ok":
                        preflight_passed += 1
                if sub_at and sub_at >= cutoff:
                    submitted += 1
                    cost_usd += float(r.cost_usd or 0.0)
                if r.status == BacklinkActionStatus.VERIFIED_LIVE.value and (
                    (ver_at and ver_at >= cutoff) or (sub_at and sub_at >= cutoff)
                ):
                    verified_live += 1
                    if r.target_domain:
                        domains.add(str(r.target_domain).lower())
                    rel = str(r.rel_attribute or "dofollow").lower()
                    if rel == "nofollow":
                        nofollow += 1
                    elif rel == "canonical":
                        canonical += 1
                    else:
                        dofollow += 1
                if (
                    r.status == BacklinkActionStatus.FAILED.value
                    and r.funnel_check_status == "link_missing"
                    and r.updated_at
                    and r.updated_at.replace(tzinfo=None) >= cutoff
                ):
                    link_lost += 1

            return {
                "discovered": discovered,
                "preflight_passed": preflight_passed,
                "submitted": submitted,
                "verified_live": verified_live,
                "dofollow": dofollow,
                "nofollow": nofollow,
                "canonical": canonical,
                "link_lost": link_lost,
                "unique_referring_domains": len(domains),
                "cost_usd": round(cost_usd, 6),
                "cost_per_verified_link": round(cost_usd / verified_live, 6) if verified_live > 0 else 0.0,
            }

        needs_human = sum(
            1 for r in rows if r.status == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
        )
        pending_approval = sum(
            1 for r in rows if r.status == BacklinkActionStatus.PENDING_APPROVAL.value
        )
        return {
            "windows": {
                "24h": _window_stats(None, hours=24),
                "7d": _window_stats(7),
                "30d": _window_stats(30),
            },
            "needs_human_action": needs_human,
            "pending_approval": pending_approval,
        }

    @staticmethod
    def _model_to_dict(model: BacklinkAction) -> dict[str, Any]:
        data = {col.name: getattr(model, col.name) for col in BacklinkAction.__table__.columns}
        data["payload"] = _safe_json_loads(data.get("payload_json"), {})
        data["execution_log"] = _safe_json_loads(data.get("execution_log_json"), [])
        data["judgement"] = _safe_json_loads(data.get("judgement_json"), None)
        data["funnel_check_evidence"] = _safe_json_loads(data.get("funnel_check_evidence_json"), None)
        return data

    async def update_funnel_check(
        self,
        action_id: int,
        *,
        status: str,
        checked_at: datetime,
        evidence: dict[str, Any],
    ) -> dict[str, Any] | None:
        model = await self.session.get(BacklinkAction, action_id)
        if model is None:
            return None
        model.funnel_check_status = status[:40]
        model.funnel_checked_at = checked_at
        model.funnel_check_evidence_json = json.dumps(evidence, ensure_ascii=False)
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(model)


class BacklinkBrowserSessionRepository(BaseRepository):
    """Encrypted domain-scoped browser session & portal credential store."""

    async def get_for_domain(
        self,
        target_domain: str,
        workspace_account_id: int | None = None,
    ) -> dict[str, Any] | None:
        domain_key = target_domain.strip().lower()
        cond = (
            BacklinkBrowserSession.workspace_account_id == workspace_account_id
            if workspace_account_id is not None
            else BacklinkBrowserSession.workspace_account_id.is_(None)
        )
        stmt = (
            select(BacklinkBrowserSession)
            .where(BacklinkBrowserSession.target_domain == domain_key, cond)
            .order_by(BacklinkBrowserSession.updated_at.desc(), BacklinkBrowserSession.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._session_to_dict(row) if row is not None else None

    async def get_latest_for_domain(self, target_domain: str) -> dict[str, Any] | None:
        domain_key = target_domain.strip().lower()
        stmt = (
            select(BacklinkBrowserSession)
            .where(BacklinkBrowserSession.target_domain == domain_key)
            .order_by(BacklinkBrowserSession.updated_at.desc(), BacklinkBrowserSession.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._session_to_dict(row) if row is not None else None

    async def upsert_session(
        self,
        *,
        target_domain: str,
        workspace_account_id: int | None = None,
        storage_state_enc: str | None = None,
        portal_username: str | None = None,
        portal_creds_enc: str | None = None,
        platform_name: str | None = None,
        profile_url: str | None = None,
        logged_in_confirmed: bool | None = None,
        profile_synced_at: datetime | None = None,
        expires_at: datetime | None = None,
        last_used_at: datetime | None = None,
    ) -> dict[str, Any]:
        domain_key = target_domain.strip().lower()
        now = utcnow()
        cond = (
            BacklinkBrowserSession.workspace_account_id == workspace_account_id
            if workspace_account_id is not None
            else BacklinkBrowserSession.workspace_account_id.is_(None)
        )
        stmt = (
            select(BacklinkBrowserSession)
            .where(BacklinkBrowserSession.target_domain == domain_key, cond)
            .limit(1)
        )
        model = (await self.session.execute(stmt)).scalar_one_or_none()
        if model is None:
            model = BacklinkBrowserSession(
                target_domain=domain_key,
                workspace_account_id=workspace_account_id,
                storage_state_enc=storage_state_enc,
                portal_username=portal_username,
                portal_creds_enc=portal_creds_enc,
                platform_name=platform_name,
                profile_url=profile_url,
                logged_in_confirmed=bool(logged_in_confirmed) if logged_in_confirmed is not None else False,
                profile_synced_at=profile_synced_at,
                expires_at=expires_at,
                last_used_at=last_used_at or now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(model)
            await self.session.flush()
            return self._session_to_dict(model)

        if storage_state_enc is not None:
            model.storage_state_enc = storage_state_enc
        if portal_username is not None:
            model.portal_username = portal_username
        if portal_creds_enc is not None:
            model.portal_creds_enc = portal_creds_enc
        if platform_name is not None:
            model.platform_name = platform_name
        if profile_url is not None:
            model.profile_url = profile_url
        if logged_in_confirmed is not None:
            model.logged_in_confirmed = logged_in_confirmed
        if profile_synced_at is not None:
            model.profile_synced_at = profile_synced_at
        if expires_at is not None:
            model.expires_at = expires_at
        model.last_used_at = last_used_at or now
        model.updated_at = now
        await self.session.flush()
        return self._session_to_dict(model)

    async def list_summaries(self, domains: list[str] | None = None) -> dict[str, dict[str, Any]]:
        stmt = select(BacklinkBrowserSession)
        if domains:
            norm = sorted({d.strip().lower() for d in domains if d and d.strip()})
            if not norm:
                return {}
            stmt = stmt.where(BacklinkBrowserSession.target_domain.in_(norm))
        stmt = stmt.order_by(
            BacklinkBrowserSession.updated_at.desc(), BacklinkBrowserSession.id.desc()
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        now = utcnow()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row.target_domain in out:
                continue
            exp = row.expires_at.replace(tzinfo=None) if row.expires_at else None
            expired = bool(exp is not None and exp <= now.replace(tzinfo=None))
            out[row.target_domain] = {
                "target_domain": row.target_domain,
                "workspace_account_id": row.workspace_account_id,
                "has_storage_state": bool(row.storage_state_enc) and not expired,
                "has_portal_creds": bool(row.portal_creds_enc),
                "portal_username": row.portal_username,
                "platform_name": row.platform_name,
                "profile_url": row.profile_url,
                "logged_in_confirmed": bool(row.logged_in_confirmed),
                "profile_synced_at": row.profile_synced_at,
                "expires_at": row.expires_at,
                "expired": expired,
                "last_used_at": row.last_used_at,
            }
        return out

    async def delete_by_domain(self, target_domain: str) -> int:
        domain_key = target_domain.strip().lower()
        res = await self.session.execute(
            delete(BacklinkBrowserSession).where(
                BacklinkBrowserSession.target_domain == domain_key
            )
        )
        return int(getattr(res, "rowcount", 0) or 0)

    @staticmethod
    def _session_to_dict(model: BacklinkBrowserSession) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in BacklinkBrowserSession.__table__.columns}
