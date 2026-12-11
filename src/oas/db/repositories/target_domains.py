"""Repository for canonical target_domains and Domain 360 aggregations."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from oas.db.models import (
    BacklinkAction,
    BacklinkBrowserSession,
    DomainEmailIntel,
    PortalCredential,
    Prospect,
    TargetDomain,
    utcnow,
)
from oas.db.repositories.base import BaseRepository
from oas.domain.enums import BacklinkActionStatus, LinkStatus, ProspectStatus, TargetDomainStatus
from oas.domain.urls import canonical_domain


def _parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except ValueError:
        pass
    return []


class TargetDomainRepository(BaseRepository):
    """Typed data access and aggregations for target_domains."""

    async def get_by_id(self, domain_id: int) -> dict[str, Any] | None:
        row = await self.session.get(TargetDomain, domain_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_domain(self, domain: str) -> dict[str, Any] | None:
        clean = canonical_domain(domain)
        if not clean:
            return None
        stmt = select(TargetDomain).where(TargetDomain.domain == clean)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def upsert_domain(
        self,
        domain: str,
        *,
        display_name: str | None = None,
        site_type: str | None = None,
        status: str | None = None,
        priority_score: int | None = None,
        last_activity_at: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        clean = canonical_domain(domain)
        if not clean:
            raise ValueError("Canonical domain cannot be empty")
        existing = (
            await self.session.execute(select(TargetDomain).where(TargetDomain.domain == clean))
        ).scalar_one_or_none()
        now = utcnow()
        if existing is not None:
            changed = False
            if display_name and not existing.display_name:
                existing.display_name = display_name[:255]
                changed = True
            if site_type and existing.site_type == "website" and site_type != "website":
                existing.site_type = site_type
                changed = True
            if status and existing.status == TargetDomainStatus.DISCOVERED.value:
                existing.status = status
                changed = True
            if last_activity_at is not None and (
                existing.last_activity_at is None or last_activity_at > existing.last_activity_at
            ):
                existing.last_activity_at = last_activity_at
                changed = True
            if changed:
                existing.updated_at = now
                await self.session.flush()
            return self._model_to_dict(existing), False

        model = TargetDomain(
            domain=clean,
            display_name=display_name[:255] if display_name else None,
            site_type=site_type or "website",
            status=status or TargetDomainStatus.DISCOVERED.value,
            priority_score=int(priority_score) if priority_score is not None else 50,
            tags_json="[]",
            links_live_count=0,
            dofollow_count=0,
            last_activity_at=last_activity_at or now,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(model)
                await self.session.flush()
            return self._model_to_dict(model), True
        except IntegrityError:
            found = (
                await self.session.execute(select(TargetDomain).where(TargetDomain.domain == clean))
            ).scalar_one()
            return self._model_to_dict(found), False

    async def update_fields(self, domain_id: int, **fields: Any) -> dict[str, Any] | None:
        model = await self.session.get(TargetDomain, domain_id)
        if model is None:
            return None
        for key, value in fields.items():
            if hasattr(model, key):
                setattr(model, key, value)
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(model)

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        site_type: str | None = None,
        auth_state: str | None = None,
        auto_run_supported: bool | None = None,
        include_blocked: bool = False,
        search: str | None = None,
        preset: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(TargetDomain.status == status)
        if site_type and site_type != "all":
            filters.append(TargetDomain.site_type == site_type)
        if auth_state and auth_state != "all":
            filters.append(TargetDomain.auth_state == auth_state)
        if auto_run_supported is not None:
            filters.append(TargetDomain.auto_run_supported.is_(bool(auto_run_supported)))
        elif (
            not include_blocked
            and status != TargetDomainStatus.SUPPRESSED.value
            and auth_state != "blocked"
            and preset != "blocked"
        ):
            filters.append(TargetDomain.auth_state != "blocked")
            filters.append(TargetDomain.status != TargetDomainStatus.SUPPRESSED.value)
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                TargetDomain.domain.ilike(term)
                | TargetDomain.display_name.ilike(term)
                | TargetDomain.tags_json.ilike(term)
            )
        if preset == "logged_in":
            filters.append(TargetDomain.auth_state.in_(["logged_in", "public_supported"]))
            filters.append(TargetDomain.auto_run_supported.is_(True))
        elif preset == "needs_login":
            filters.append(TargetDomain.auth_state.in_(["unclassified", "login_required"]))
        elif preset == "blocked":
            filters.append(
                or_(
                    TargetDomain.auth_state == "blocked",
                    TargetDomain.status == TargetDomainStatus.SUPPRESSED.value,
                )
            )
        elif preset == "has_live_links":
            filters.append(TargetDomain.links_live_count > 0)
        elif preset == "has_saved_profile":
            filters.append(TargetDomain.id.in_(select(PortalCredential.target_domain_id)))
        elif preset == "needs_action":
            filters.append(
                or_(
                    TargetDomain.id.in_(
                        select(BacklinkAction.target_domain_id).where(
                            BacklinkAction.target_domain_id.is_not(None),
                            BacklinkAction.status.in_(
                                [
                                    BacklinkActionStatus.PENDING_APPROVAL.value,
                                    BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                                ]
                            ),
                        )
                    ),
                    TargetDomain.id.in_(
                        select(Prospect.target_domain_id).where(
                            Prospect.target_domain_id.is_not(None),
                            Prospect.status.in_(
                                [
                                    ProspectStatus.QUALIFIED.value,
                                    ProspectStatus.NEEDS_REVIEW.value,
                                ]
                            ),
                        )
                    ),
                    TargetDomain.id.in_(
                        select(PortalCredential.target_domain_id).where(
                            PortalCredential.verification_status.in_(
                                ["unverified", "needs_attention"]
                            )
                        )
                    ),
                )
            )
        elif preset == "email_ready":
            filters.append(
                TargetDomain.id.in_(
                    select(Prospect.target_domain_id).where(
                        Prospect.target_domain_id.is_not(None),
                        Prospect.contact_email.is_not(None),
                        Prospect.status != ProspectStatus.SUPPRESSED.value,
                        Prospect.email_verification_status.in_(["verified", "risky", "guess"]),
                    )
                )
            )

        stmt = (
            select(TargetDomain)
            .where(*filters)
            .order_by(
                TargetDomain.links_live_count.desc(),
                TargetDomain.priority_score.desc(),
                TargetDomain.last_activity_at.desc(),
                TargetDomain.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        count_stmt = select(func.count(TargetDomain.id)).where(*filters)
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)

        items = [self._model_to_dict(r) for r in rows]
        if not items:
            return items, total

        domain_ids = [int(i["id"]) for i in items]
        domain_names = [str(i["domain"]) for i in items]

        # Batch enrich counts for visible rows
        p_rows = (
            await self.session.execute(
                select(
                    Prospect.target_domain_id,
                    Prospect.domain,
                    Prospect.status,
                    Prospect.email_verification_status,
                    Prospect.deliverability_score,
                    Prospect.contact_email,
                ).where(
                    or_(
                        Prospect.target_domain_id.in_(domain_ids),
                        Prospect.domain.in_(domain_names),
                    )
                )
            )
        ).all()
        a_rows = (
            await self.session.execute(
                select(
                    BacklinkAction.target_domain_id,
                    BacklinkAction.target_domain,
                    BacklinkAction.funnel,
                    BacklinkAction.status,
                ).where(
                    or_(
                        BacklinkAction.target_domain_id.in_(domain_ids),
                        BacklinkAction.target_domain.in_(domain_names),
                    )
                )
            )
        ).all()
        c_rows = (
            await self.session.execute(
                select(
                    PortalCredential.target_domain_id,
                    PortalCredential.verification_status,
                ).where(PortalCredential.target_domain_id.in_(domain_ids))
            )
        ).all()
        s_rows = (
            await self.session.execute(
                select(
                    BacklinkBrowserSession.target_domain,
                    BacklinkBrowserSession.storage_state_enc,
                    BacklinkBrowserSession.logged_in_confirmed,
                    BacklinkBrowserSession.expires_at,
                ).where(BacklinkBrowserSession.target_domain.in_(domain_names))
            )
        ).all()
        intel_rows = (
            await self.session.execute(
                select(DomainEmailIntel).where(DomainEmailIntel.domain.in_(domain_names))
            )
        ).scalars().all()

        id_by_name = {str(i["domain"]): int(i["id"]) for i in items}
        p_map: dict[int, dict[str, Any]] = {did: {"count": 0, "best_score": 0.0, "best_verif": None, "attention": 0} for did in domain_ids}
        for tid, raw_dom, p_status, verif_status, score, email in p_rows:
            did = int(tid) if tid is not None and int(tid) in p_map else id_by_name.get(canonical_domain(str(raw_dom or "")))
            if did is None or did not in p_map:
                continue
            bucket = p_map[did]
            bucket["count"] += 1
            if email and float(score or 0.0) >= bucket["best_score"]:
                bucket["best_score"] = float(score or 0.0)
                bucket["best_verif"] = verif_status
            if p_status in {ProspectStatus.QUALIFIED.value, ProspectStatus.NEEDS_REVIEW.value}:
                bucket["attention"] += 1

        a_map: dict[int, dict[str, Any]] = {did: {"count": 0, "funnels": set(), "attention": 0} for did in domain_ids}
        for tid, raw_dom, funnel, a_status in a_rows:
            did = int(tid) if tid is not None and int(tid) in a_map else id_by_name.get(canonical_domain(str(raw_dom or "")))
            if did is None or did not in a_map:
                continue
            bucket = a_map[did]
            bucket["count"] += 1
            if funnel:
                bucket["funnels"].add(str(funnel))
            if a_status in {BacklinkActionStatus.PENDING_APPROVAL.value, BacklinkActionStatus.NEEDS_HUMAN_ACTION.value}:
                bucket["attention"] += 1

        c_map: dict[int, dict[str, int]] = {did: {"count": 0, "attention": 0} for did in domain_ids}
        for tid, v_status in c_rows:
            did = int(tid)
            if did in c_map:
                c_map[did]["count"] += 1
                if v_status in {"unverified", "needs_attention"}:
                    c_map[did]["attention"] += 1

        now_naive = utcnow().replace(tzinfo=None)
        session_map: dict[str, bool] = {}
        for s_dom, storage_enc, logged_in, exp in s_rows:
            dom = canonical_domain(str(s_dom or ""))
            not_exp = exp is None or exp.replace(tzinfo=None) > now_naive
            if dom and not_exp and (bool(storage_enc) or bool(logged_in)):
                session_map[dom] = True

        intel_map = {str(r.domain): {"mx_provider": r.mx_provider, "is_catch_all": r.is_catch_all} for r in intel_rows}

        for item in items:
            did = int(item["id"])
            dom = str(item["domain"])
            p_info = p_map[did]
            a_info = a_map[did]
            c_info = c_map[did]
            item["prospects_count"] = p_info["count"]
            item["actions_count"] = a_info["count"]
            item["credentials_count"] = c_info["count"]
            item["active_funnels"] = sorted(a_info["funnels"])
            item["best_deliverability_score"] = round(float(p_info["best_score"]), 3)
            item["best_verification_status"] = p_info["best_verif"]
            item["has_session"] = bool(session_map.get(dom, False))
            item["needs_attention_count"] = p_info["attention"] + a_info["attention"] + c_info["attention"]
            item["mx_provider"] = (intel_map.get(dom) or {}).get("mx_provider")
            item["is_catch_all"] = (intel_map.get(dom) or {}).get("is_catch_all")

        return items, total

    async def recompute_link_counts(self, domain_id: int) -> dict[str, Any] | None:
        model = await self.session.get(TargetDomain, domain_id)
        if model is None:
            return None
        dom = model.domain

        actions = (
            await self.session.execute(
                select(BacklinkAction.id, BacklinkAction.status, BacklinkAction.rel_attribute).where(
                    or_(BacklinkAction.target_domain_id == domain_id, BacklinkAction.target_domain == dom)
                )
            )
        ).all()
        prospects = (
            await self.session.execute(
                select(Prospect.id, Prospect.status, Prospect.link_status).where(
                    or_(Prospect.target_domain_id == domain_id, Prospect.domain == dom)
                )
            )
        ).all()
        creds = (
            await self.session.execute(
                select(
                    PortalCredential.id,
                    PortalCredential.backlink_action_id,
                    PortalCredential.backlink_verified,
                    PortalCredential.verified_rel,
                ).where(PortalCredential.target_domain_id == domain_id)
            )
        ).all()

        live_action_ids: set[int] = set()
        live_count = 0
        dofollow_count = 0

        for aid, status_val, rel_attr in actions:
            if status_val == BacklinkActionStatus.VERIFIED_LIVE.value:
                live_action_ids.add(int(aid))
                live_count += 1
                if str(rel_attr or "").lower() in {"dofollow", "live"}:
                    dofollow_count += 1

        for _pid, status_val, link_status in prospects:
            if status_val == ProspectStatus.WON.value and link_status in {
                LinkStatus.LIVE.value,
                LinkStatus.NOFOLLOW.value,
            }:
                live_count += 1
                if link_status == LinkStatus.LIVE.value:
                    dofollow_count += 1

        for _cid, linked_aid, b_verif, v_rel in creds:
            if not b_verif:
                continue
            if linked_aid is not None and int(linked_aid) in live_action_ids:
                continue
            live_count += 1
            if str(v_rel or "").lower() in {"dofollow", "live"}:
                dofollow_count += 1

        model.links_live_count = live_count
        model.dofollow_count = dofollow_count
        if live_count > 0 and model.status != TargetDomainStatus.SUPPRESSED.value:
            model.status = TargetDomainStatus.WON.value
        model.updated_at = utcnow()
        await self.session.flush()
        return self._model_to_dict(model)

    async def get_summary_counts(self) -> dict[str, Any]:
        total = int((await self.session.execute(select(func.count(TargetDomain.id)))).scalar_one() or 0)
        with_live = int(
            (
                await self.session.execute(
                    select(func.count(TargetDomain.id)).where(TargetDomain.links_live_count > 0)
                )
            ).scalar_one()
            or 0
        )
        by_status_rows = (
            await self.session.execute(
                select(TargetDomain.status, func.count(TargetDomain.id)).group_by(TargetDomain.status)
            )
        ).all()
        by_auth_rows = (
            await self.session.execute(
                select(TargetDomain.auth_state, func.count(TargetDomain.id)).group_by(
                    TargetDomain.auth_state
                )
            )
        ).all()
        return {
            "total_domains": total,
            "domains_with_live_links": with_live,
            "by_status": {str(st): int(cnt) for st, cnt in by_status_rows},
            "by_auth_state": {str(st): int(cnt) for st, cnt in by_auth_rows},
        }

    @staticmethod
    def _model_to_dict(model: TargetDomain) -> dict[str, Any]:
        data = {col.name: getattr(model, col.name) for col in TargetDomain.__table__.columns}
        data["tags"] = _parse_tags(data.get("tags_json"))
        return data
