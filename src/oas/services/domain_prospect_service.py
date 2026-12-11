"""Domain-centric prospect hub service: Domain 360° aggregation and Next Best Plays engine."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select, update

from oas.config import Settings
from oas.db.models import BacklinkAction, CodebasePr, Draft, EmailSent, Prospect, Reply, utcnow
from oas.db.uow import AsyncUnitOfWork, UoWFactory
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkFunnel,
    DraftStatus,
    LinkStatus,
    ProspectStatus,
    SiteAuthState,
    SuppressionEntryType,
    SuppressionReason,
    TargetDomainSiteType,
    TargetDomainStatus,
)
from oas.domain.errors import NotFoundError, PolicyDeniedError, ValidationError
from oas.domain.urls import canonical_domain

if TYPE_CHECKING:
    from oas.services.credential_service import CredentialService
    from oas.services.discovery_service import DiscoveryService
    from oas.services.shared_browser_service import SharedBrowserService


def infer_site_type(domain: str, *, funnel: str | None = None) -> str:
    low = canonical_domain(domain)
    if low == "github.com" or low.endswith(".github.io"):
        return TargetDomainSiteType.GITHUB.value
    if low.endswith(".edu") or ".edu." in low or ".ac." in low:
        return TargetDomainSiteType.EDU.value
    if funnel in {BacklinkFunnel.DIRECTORY_LAUNCHPAD.value, BacklinkFunnel.BRAND_PROFILE.value}:
        return TargetDomainSiteType.DIRECTORY.value
    return TargetDomainSiteType.WEBSITE.value


async def _backfill_orphan_domain_links_in_uow(
    uow: AsyncUnitOfWork, dom: str, dom_id: int
) -> None:
    www_dom = f"www.{dom}"
    await uow.session.execute(
        update(Prospect)
        .where(
            Prospect.target_domain_id.is_(None),
            func.lower(Prospect.domain).in_([dom, www_dom]),
        )
        .values(target_domain_id=dom_id)
    )
    await uow.session.execute(
        update(BacklinkAction)
        .where(
            BacklinkAction.target_domain_id.is_(None),
            func.lower(BacklinkAction.target_domain).in_([dom, www_dom]),
        )
        .values(target_domain_id=dom_id)
    )
    await uow.session.execute(
        update(EmailSent)
        .where(
            EmailSent.target_domain_id.is_(None),
            or_(
                func.lower(EmailSent.recipient_domain).in_([dom, www_dom]),
                EmailSent.prospect_id.in_(
                    select(Prospect.id).where(Prospect.target_domain_id == dom_id)
                ),
            ),
        )
        .values(target_domain_id=dom_id)
    )
    await uow.target_domains.recompute_link_counts(dom_id)


async def ensure_target_domain_in_uow(
    uow: AsyncUnitOfWork,
    raw_domain_or_url: str,
    *,
    site_type: str | None = None,
    status: str | None = None,
    display_name: str | None = None,
    funnel: str | None = None,
    activity_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Idempotently ensure a canonical target_domains row exists inside the active UoW."""
    dom = canonical_domain(raw_domain_or_url)
    if not dom:
        return None
    inferred_type = site_type or infer_site_type(dom, funnel=funnel)
    row, created = await uow.target_domains.upsert_domain(
        dom,
        display_name=display_name,
        site_type=inferred_type,
        status=status,
        last_activity_at=activity_at or utcnow(),
    )
    if created:
        await _backfill_orphan_domain_links_in_uow(uow, dom, int(row["id"]))
    return row


def _as_naive(dt: Any) -> datetime | None:
    if isinstance(dt, datetime):
        return dt.replace(tzinfo=None)
    if isinstance(dt, str) and dt.strip():
        try:
            return datetime.fromisoformat(dt.strip().replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def _parse_notes_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def compute_next_plays(
    *,
    domain_row: dict[str, Any],
    prospects: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    credentials: list[dict[str, Any]],
    drafts: list[dict[str, Any]],
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Deterministic gap engine recommending high-leverage 1-click next actions for a domain."""
    ref_now = (now or utcnow()).replace(tzinfo=None)
    stale_cutoff = ref_now - timedelta(days=14)
    plays: list[dict[str, Any]] = []

    drafted_prospect_ids = {
        int(d["prospect_id"])
        for d in drafts
        if d.get("prospect_id") is not None
        and d.get("status") in {"pending", "approved", "queued_send", "sending", "sent"}
    }
    contact_form_prospect_ids = {
        int(a["prospect_id"])
        for a in actions
        if a.get("prospect_id") is not None and a.get("funnel") == BacklinkFunnel.CONTACT_FORM.value
    }

    # 1. Broken link / topic match with verified or eligible email and no active draft
    for p in prospects:
        if p.get("status") in {ProspectStatus.SUPPRESSED.value, ProspectStatus.DISQUALIFIED.value, ProspectStatus.WON.value}:
            continue
        pid = int(p["id"])
        email = str(p.get("contact_email") or "").strip()
        verif = str(p.get("email_verification_status") or "guess")
        mode = str(p.get("discovery_mode") or "broken_link")
        if email and verif in {"verified", "risky", "guess"} and pid not in drafted_prospect_ids:
            if mode in {"brand_mention", "competitor_resource"}:
                plays.append(
                    {
                        "id": f"pitch:{pid}",
                        "code": "queue_attribution_pitch",
                        "priority": 90 if verif == "verified" else 75,
                        "title": "Queue Attribution / Roundup Pitch",
                        "reason": f"{mode.replace('_', ' ').title()} found on {p['target_url']} with contact {email} ({verif}).",
                        "action_type": "create_draft",
                        "funnel": BacklinkFunnel.LISTICLE_ROUNDUP.value
                        if mode == "competitor_resource"
                        else BacklinkFunnel.SYNDICATION_RECLAIM.value,
                        "payload": {"prospect_id": pid, "target_url": p["target_url"]},
                    }
                )
            else:
                plays.append(
                    {
                        "id": f"draft:{pid}",
                        "code": "generate_draft",
                        "priority": 95 if verif == "verified" else 78,
                        "title": "Generate Broken-Link Draft"
                        if p.get("broken_url")
                        else "Generate Resource Pitch Draft",
                        "reason": f"Contact {email} ({verif}) is ready on {p['target_url']}.",
                        "action_type": "create_draft",
                        "funnel": BacklinkFunnel.BROKEN_LINK.value,
                        "payload": {"prospect_id": pid, "target_url": p["target_url"]},
                    }
                )
            break

    # 2. No valid email, or /contact /submit form detected -> Contact Form Funnel (Funnel 2)
    for p in prospects:
        if p.get("status") in {ProspectStatus.SUPPRESSED.value, ProspectStatus.DISQUALIFIED.value, ProspectStatus.WON.value}:
            continue
        pid = int(p["id"])
        if pid in contact_form_prospect_ids:
            continue
        email = str(p.get("contact_email") or "").strip()
        verif = str(p.get("email_verification_status") or "guess")
        notes_obj = _parse_notes_json(p.get("notes"))
        form_urls = notes_obj.get("contact_form_urls") or []
        has_form = isinstance(form_urls, list) and len(form_urls) > 0
        no_good_email = (not email) or verif == "invalid"
        if no_good_email or has_form:
            plays.append(
                {
                    "id": f"contact_form:{pid}",
                    "code": "launch_contact_form",
                    "priority": 84 if has_form else 72,
                    "title": "Launch Contact Form Funnel (Funnel 2)",
                    "reason": (
                        f"Detected submission form ({form_urls[0]}) on {domain_row['domain']}."
                        if has_form
                        else f"No verified email on {p['target_url']}; route outreach via Funnel 2 contact form."
                    ),
                    "action_type": "create_contact_form",
                    "funnel": BacklinkFunnel.CONTACT_FORM.value,
                    "payload": {
                        "prospect_id": pid,
                        "target_url": str(form_urls[0]) if has_form else p["target_url"],
                    },
                }
            )
            break

    # 3. Directory / SaaS site without saved profile or active/submitted directory listing -> Funnel 1
    dir_actions = [
        a
        for a in actions
        if a.get("funnel") in {BacklinkFunnel.DIRECTORY_LAUNCHPAD.value, BacklinkFunnel.BRAND_PROFILE.value}
        and a.get("status") != BacklinkActionStatus.REJECTED.value
    ]
    submitted_or_live_dir = any(
        a.get("status") in {BacklinkActionStatus.SUBMITTED.value, BacklinkActionStatus.VERIFIED_LIVE.value}
        for a in dir_actions
    )
    if (
        domain_row.get("site_type") in {TargetDomainSiteType.DIRECTORY.value, TargetDomainSiteType.SAAS.value}
        and not credentials
        and not submitted_or_live_dir
    ):
        existing_dir = next(
            (
                a
                for a in dir_actions
                if a.get("status")
                in {
                    BacklinkActionStatus.DISCOVERED.value,
                    BacklinkActionStatus.PENDING_APPROVAL.value,
                    BacklinkActionStatus.APPROVED.value,
                    BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                }
            ),
            None,
        )
        plays.append(
            {
                "id": f"directory:{domain_row['id']}",
                "code": "run_directory_submit",
                "priority": 88,
                "title": "Run Directory Submission (Funnel 1)",
                "reason": (
                    f"Directory action #{existing_dir['id']} ({existing_dir['status']}) is queued with no saved profile yet."
                    if existing_dir
                    else f"{domain_row['domain']} is classified as a directory with no saved profile or submission yet."
                ),
                "action_type": "approve_and_execute_action" if existing_dir else "prepare_directory",
                "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                "payload": {
                    "action_id": existing_dir["id"] if existing_dir else None,
                    "target_url": (existing_dir["target_url"] if existing_dir else f"https://{domain_row['domain']}/"),
                },
            }
        )

    # 4. Saved profile created, not yet verified -> Verify Login & Public Profile URL
    unverified_cred = next(
        (
            c
            for c in credentials
            if c.get("verification_status") in {"unverified", "needs_attention"}
            or not c.get("login_verified")
            or not c.get("profile_url_verified")
        ),
        None,
    )
    if unverified_cred is not None:
        plays.append(
            {
                "id": f"verify_cred:{unverified_cred['id']}",
                "code": "verify_profile",
                "priority": 86,
                "title": "Verify Login & Public Profile URL",
                "reason": (
                    f"Saved profile on {unverified_cred['platform_name']} "
                    f"({unverified_cred['login_email']}) is '{unverified_cred['verification_status']}'."
                ),
                "action_type": "verify_credential",
                "funnel": BacklinkFunnel.BRAND_PROFILE.value,
                "payload": {
                    "credential_id": unverified_cred["id"],
                    "profile_url": unverified_cred.get("profile_url") or unverified_cred["portal_url"],
                },
            }
        )

    # 5. Live link not verified in 14+ days (or never checked) -> Run Live Link Check Now
    needs_stale_check = False
    for a in actions:
        if a.get("status") in {BacklinkActionStatus.SUBMITTED.value, BacklinkActionStatus.VERIFIED_LIVE.value}:
            checked = _as_naive(a.get("verified_at"))
            if checked is None or checked <= stale_cutoff:
                needs_stale_check = True
                break
    if not needs_stale_check:
        for p in prospects:
            if p.get("status") == ProspectStatus.WON.value:
                checked = _as_naive(p.get("link_verified_at"))
                if checked is None or checked <= stale_cutoff:
                    needs_stale_check = True
                    break
    if not needs_stale_check:
        for c in credentials:
            if c.get("backlink_verified") or c.get("profile_url"):
                checked = _as_naive(c.get("last_checked_at") or c.get("verified_at"))
                if checked is None or checked <= stale_cutoff:
                    needs_stale_check = True
                    break

    if needs_stale_check:
        plays.append(
            {
                "id": f"verify_links:{domain_row['id']}",
                "code": "verify_live_links",
                "priority": 80,
                "title": "Run Live Link Check Now",
                "reason": "Submitted or live backlinks/profiles have not been verified within the last 14 days.",
                "action_type": "verify_domain_links",
                "funnel": "verification",
                "payload": {"domain_id": domain_row["id"]},
            }
        )

    plays.sort(key=lambda item: int(item.get("priority") or 0), reverse=True)
    return plays


class DomainProspectService:
    """Domain-centric prospect hub, 360° telemetry, and live link refresh."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        discovery_service: DiscoveryService | None = None,
        credential_service: CredentialService | None = None,
        shared_browser: SharedBrowserService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._discovery = discovery_service
        self._credentials = credential_service
        self._shared_browser = shared_browser

    def bind_services(
        self,
        *,
        discovery_service: DiscoveryService,
        credential_service: CredentialService,
        shared_browser: SharedBrowserService | None = None,
    ) -> None:
        self._discovery = discovery_service
        self._credentials = credential_service
        if shared_browser is not None:
            self._shared_browser = shared_browser

    async def list_domains(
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
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            items, total = await uow.target_domains.list_filtered(
                status=status,
                site_type=site_type,
                auth_state=auth_state,
                auto_run_supported=auto_run_supported,
                include_blocked=include_blocked,
                search=search,
                preset=preset,
                limit=limit,
                offset=offset,
            )
            summary = await uow.target_domains.get_summary_counts()
        return {
            "domains": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "summary": summary,
        }

    async def create_domain(
        self,
        *,
        domain: str,
        display_name: str | None = None,
        site_type: str = TargetDomainSiteType.WEBSITE.value,
        priority_score: int = 50,
        tags: list[str] | None = None,
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        clean = canonical_domain(domain)
        if not clean:
            raise ValidationError("Valid domain or URL is required")
        if site_type not in {item.value for item in TargetDomainSiteType}:
            raise ValidationError(f"Unsupported site_type '{site_type}'")

        async with self._uow_factory() as uow:
            row, created = await uow.target_domains.upsert_domain(
                clean,
                display_name=display_name,
                site_type=site_type,
                priority_score=max(0, min(100, int(priority_score))),
            )
            if created:
                await _backfill_orphan_domain_links_in_uow(uow, clean, int(row["id"]))
                refreshed = await uow.target_domains.get_by_id(int(row["id"]))
                if refreshed is not None:
                    row = refreshed
            if tags is not None or notes is not None or (not created and display_name is not None):
                updates: dict[str, Any] = {}
                if display_name is not None:
                    updates["display_name"] = display_name.strip() or None
                if tags is not None:
                    updates["tags_json"] = json.dumps([t.strip() for t in tags if t.strip()])
                if notes is not None:
                    updates["notes"] = notes
                if updates:
                    row = await uow.target_domains.update_fields(int(row["id"]), **updates) or row

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="target_domain.created" if created else "target_domain.upserted",
                entity_type="target_domain",
                entity_id=row["id"],
                after=row,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "target_domain.updated", "payload": row})
        return row

    async def update_domain(
        self,
        domain_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        cleaned: dict[str, Any] = {}
        if "display_name" in updates:
            cleaned["display_name"] = str(updates["display_name"]).strip()[:255] if updates["display_name"] else None
        if "site_type" in updates and updates["site_type"] is not None:
            st = str(updates["site_type"]).strip()
            if st not in {item.value for item in TargetDomainSiteType}:
                raise ValidationError(f"Unsupported site_type '{st}'")
            cleaned["site_type"] = st
        if "status" in updates and updates["status"] is not None:
            ds = str(updates["status"]).strip()
            if ds not in {item.value for item in TargetDomainStatus}:
                raise ValidationError(f"Unsupported domain status '{ds}'")
            cleaned["status"] = ds
        if "priority_score" in updates and updates["priority_score"] is not None:
            cleaned["priority_score"] = max(0, min(100, int(updates["priority_score"])))
        if "tags" in updates and updates["tags"] is not None:
            cleaned["tags_json"] = json.dumps(
                [str(t).strip() for t in updates["tags"] if str(t).strip()]
            )
        if "notes" in updates:
            cleaned["notes"] = updates["notes"]
        if "reminder_at" in updates:
            cleaned["reminder_at"] = updates["reminder_at"]

        async with self._uow_factory() as uow:
            before = await uow.target_domains.get_by_id(domain_id)
            if before is None:
                raise NotFoundError(f"TargetDomain #{domain_id} not found")
            after = (
                await uow.target_domains.update_fields(domain_id, **cleaned)
                if cleaned
                else before
            )
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="target_domain.updated",
                entity_type="target_domain",
                entity_id=domain_id,
                before=before,
                after=after,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "target_domain.updated", "payload": after})
        return after

    async def get_domain_360(self, domain_id: int) -> dict[str, Any]:
        """Return full Domain 360° payload: intel, achieved, next plays, opportunities, contacts, vault, timeline."""
        async with self._uow_factory() as uow:
            domain_row = await uow.target_domains.get_by_id(domain_id)
            if domain_row is None:
                raise NotFoundError(f"TargetDomain #{domain_id} not found")

            dom = str(domain_row["domain"])
            intel = await uow.domain_intel.get_by_domain(dom)
            prospects = await uow.prospects.list_by_target_domain(domain_id, dom, limit=250)
            actions = await uow.backlinks.list_by_target_domain(domain_id, dom, limit=250)
            credentials, _ = await uow.portal_credentials.list_filtered(
                target_domain_id=domain_id, limit=100, offset=0
            )
            sessions_map = await uow.backlink_sessions.list_summaries([dom])

            prospect_ids = [int(p["id"]) for p in prospects]
            drafts: list[dict[str, Any]] = []
            if prospect_ids:
                draft_rows = (
                    await uow.session.execute(
                        select(Draft)
                        .where(Draft.prospect_id.in_(prospect_ids))
                        .order_by(Draft.updated_at.desc(), Draft.id.desc())
                    )
                ).scalars().all()
                drafts = [uow.drafts._model_to_dict(d) for d in draft_rows]

            emails_sent = await uow.outreach.list_by_target_domain(
                domain_id, dom, prospect_ids=prospect_ids, limit=100
            )

            reply_cond = (
                (Reply.prospect_id.in_(prospect_ids) | Reply.from_email.ilike(f"%@{dom}"))
                if prospect_ids
                else Reply.from_email.ilike(f"%@{dom}")
            )
            reply_rows = (
                await uow.session.execute(
                    select(Reply)
                    .where(reply_cond)
                    .order_by(Reply.received_at.desc(), Reply.id.desc())
                    .limit(100)
                )
            ).scalars().all()
            replies = [uow.replies._model_to_dict(r) for r in reply_rows]

            # Check CodebasePRs / external OSS PRs matching this domain
            pr_rows = (
                await uow.session.execute(
                    select(CodebasePr)
                    .where(CodebasePr.github_url.ilike(f"%{dom}%"))
                    .order_by(CodebasePr.updated_at.desc())
                    .limit(50)
                )
            ).scalars().all()
            prs = [uow.prs._model_to_dict(pr) for pr in pr_rows]

            # Cached robots.txt status if probed
            robots_status = "unknown"
            for scheme in ("https", "http"):
                cached_robots = await uow.api_cache.get(f"robots_txt:{scheme}://{dom}")
                if isinstance(cached_robots, dict):
                    raw_txt = str(cached_robots.get("text") or "")
                    if not raw_txt.strip():
                        robots_status = "open"
                    elif "disallow: /" in raw_txt.lower():
                        robots_status = "restricted"
                    else:
                        robots_status = "allowed"
                    break

        # Build deduplicated contacts list
        contacts_by_email: dict[str, dict[str, Any]] = {}
        for p in prospects:
            email = str(p.get("contact_email") or "").strip().lower()
            if email:
                existing_c = contacts_by_email.get(email)
                score = float(p.get("deliverability_score") or 0.0)
                if existing_c is None or score >= float(existing_c.get("deliverability_score") or 0.0):
                    contacts_by_email[email] = {
                        "email": email,
                        "name": p.get("contact_name"),
                        "role": p.get("contact_role"),
                        "source": p.get("contact_source") or "unknown",
                        "confidence": float(p.get("contact_confidence") or 0.0),
                        "verification_status": p.get("email_verification_status") or "guess",
                        "deliverability_score": score,
                        "mx_provider": p.get("email_mx_provider") or (intel or {}).get("mx_provider"),
                        "is_catch_all": p.get("email_is_catch_all"),
                        "prospect_id": p["id"],
                        "is_primary": True,
                    }
            for sc in p.get("secondary_contacts") or []:
                if not isinstance(sc, dict) or not sc.get("email"):
                    continue
                s_email = str(sc["email"]).strip().lower()
                if s_email and s_email not in contacts_by_email:
                    contacts_by_email[s_email] = {
                        "email": s_email,
                        "name": sc.get("name"),
                        "role": None,
                        "source": sc.get("source") or "secondary",
                        "confidence": float(sc.get("confidence") or 0.5),
                        "verification_status": "guess",
                        "deliverability_score": float(sc.get("confidence") or 0.5),
                        "mx_provider": (intel or {}).get("mx_provider"),
                        "is_catch_all": (intel or {}).get("is_catch_all"),
                        "prospect_id": p["id"],
                        "is_primary": False,
                    }

        contacts = sorted(
            contacts_by_email.values(),
            key=lambda c: (not bool(c["is_primary"]), -float(c["deliverability_score"])),
        )

        # Build Achieved summary
        live_links: list[dict[str, Any]] = []
        for a in actions:
            if a.get("status") == BacklinkActionStatus.VERIFIED_LIVE.value:
                live_links.append(
                    {
                        "source_type": "backlink_action",
                        "source_id": a["id"],
                        "funnel": a["funnel"],
                        "result_url": a.get("result_url") or a["target_url"],
                        "rel_attribute": a.get("rel_attribute") or "dofollow",
                        "verified_at": a.get("verified_at"),
                    }
                )
        for p in prospects:
            if p.get("status") == ProspectStatus.WON.value and p.get("link_status") in {
                LinkStatus.LIVE.value,
                LinkStatus.NOFOLLOW.value,
            }:
                live_links.append(
                    {
                        "source_type": "prospect",
                        "source_id": p["id"],
                        "funnel": p.get("discovery_mode") or "broken_link",
                        "result_url": p.get("link_found_url") or p["target_url"],
                        "rel_attribute": "dofollow" if p.get("link_status") == "live" else "nofollow",
                        "anchor_text": p.get("anchor_text"),
                        "verified_at": p.get("link_verified_at"),
                    }
                )
        for c in credentials:
            if c.get("backlink_verified"):
                live_links.append(
                    {
                        "source_type": "portal_credential",
                        "source_id": c["id"],
                        "funnel": "brand_profile",
                        "result_url": c.get("profile_url") or c["portal_url"],
                        "rel_attribute": c.get("verified_rel") or "nofollow",
                        "verified_at": c.get("verified_at") or c.get("last_checked_at"),
                    }
                )

        verified_profiles = [
            c
            for c in credentials
            if c.get("verification_status") in {"manual_verified", "live_verified"}
            or c.get("login_verified")
        ]
        merged_prs = [pr for pr in prs if pr.get("status") == "merged"]
        positive_replies = [r for r in replies if r.get("classification") == "positive"]

        # Build unified opportunities list
        opportunities: list[dict[str, Any]] = []
        for p in prospects:
            opportunities.append(
                {
                    "kind": "prospect",
                    "id": p["id"],
                    "funnel": p.get("discovery_mode") or "broken_link",
                    "target_url": p["target_url"],
                    "broken_url": p.get("broken_url"),
                    "anchor_text": p.get("anchor_text"),
                    "suggested_tool_url": p.get("suggested_tool_url"),
                    "status": p["status"],
                    "link_status": p.get("link_status"),
                    "contact_email": p.get("contact_email"),
                    "email_verification_status": p.get("email_verification_status"),
                    "notes": p.get("notes"),
                    "updated_at": p.get("updated_at") or p.get("created_at"),
                }
            )
        for a in actions:
            opportunities.append(
                {
                    "kind": "backlink_action",
                    "id": a["id"],
                    "funnel": a["funnel"],
                    "action_type": a["action_type"],
                    "target_url": a["target_url"],
                    "result_url": a.get("result_url"),
                    "rel_attribute": a.get("rel_attribute"),
                    "status": a["status"],
                    "needs_human_reason": a.get("needs_human_reason"),
                    "screenshot_path": a.get("screenshot_path"),
                    "last_paused_url": a.get("last_paused_url"),
                    "verified_at": a.get("verified_at"),
                    "updated_at": a.get("updated_at") or a.get("created_at"),
                }
            )
        opportunities.sort(
            key=lambda row: _as_naive(row.get("updated_at")) or datetime.min,
            reverse=True,
        )

        # Build unified chronological activity timeline
        timeline: list[dict[str, Any]] = []
        for p in prospects:
            timeline.append(
                {
                    "ts": p.get("created_at"),
                    "type": "prospect_discovered",
                    "title": f"Prospect discovered ({p.get('discovery_mode') or 'broken_link'})",
                    "detail": p.get("target_url"),
                }
            )
        for a in actions:
            for log in a.get("execution_log") or []:
                if isinstance(log, dict):
                    timeline.append(
                        {
                            "ts": log.get("ts") or a.get("updated_at"),
                            "type": f"action_{log.get('event') or 'log'}",
                            "title": f"Action #{a['id']} ({a['funnel']}): {log.get('event') or 'update'}",
                            "detail": log.get("summary") or log.get("detail") or log.get("result_url") or a["target_url"],
                        }
                    )
        for e in emails_sent:
            timeline.append(
                {
                    "ts": e.get("sent_at") or e.get("created_at"),
                    "type": "email_sent",
                    "title": f"Email {e.get('status')} to {e.get('to_email')}",
                    "detail": e.get("subject"),
                }
            )
        for r in replies:
            timeline.append(
                {
                    "ts": r.get("received_at") or r.get("created_at"),
                    "type": "reply_received",
                    "title": f"Reply ({r.get('classification')}) from {r.get('from_email')}",
                    "detail": r.get("subject") or str(r.get("body_text") or "")[:140],
                }
            )
        for c in credentials:
            timeline.append(
                {
                    "ts": c.get("created_at"),
                    "type": "credential_saved",
                    "title": f"Profile saved on {c['platform_name']} ({c['login_email']})",
                    "detail": c.get("profile_url") or c["portal_url"],
                }
            )
            if c.get("verified_at"):
                timeline.append(
                    {
                        "ts": c.get("verified_at"),
                        "type": "credential_verified",
                        "title": f"Profile verified ({c['verification_status']})",
                        "detail": c.get("verified_rel") or c.get("profile_url") or c["portal_url"],
                    }
                )
        timeline.sort(
            key=lambda ev: _as_naive(ev.get("ts")) or datetime.min,
            reverse=True,
        )

        # Browser session summary with hours remaining
        now_naive = utcnow().replace(tzinfo=None)
        sess = sessions_map.get(dom)
        browser_sessions: list[dict[str, Any]] = []
        if sess is not None:
            exp = _as_naive(sess.get("expires_at"))
            hours_rem = (
                round(max(0.0, (exp - now_naive).total_seconds() / 3600.0), 1)
                if exp is not None
                else None
            )
            browser_sessions.append({**sess, "hours_remaining": hours_rem})

        next_plays = compute_next_plays(
            domain_row=domain_row,
            prospects=prospects,
            actions=actions,
            credentials=credentials,
            drafts=drafts,
            now=now_naive,
        )

        return {
            "domain": {
                **domain_row,
                "email_intel": intel,
                "robots_txt_status": robots_status,
                "saved_profiles_count": len(credentials),
            },
            "achieved": {
                "live_links": live_links,
                "verified_profiles": verified_profiles,
                "merged_prs": merged_prs,
                "positive_replies": positive_replies,
            },
            "next_plays": next_plays,
            "opportunities": opportunities,
            "contacts": contacts,
            "drafts": drafts,
            "emails_sent": emails_sent,
            "replies": replies,
            "credentials": credentials,
            "browser_sessions": browser_sessions,
            "timeline": timeline[:150],
        }

    async def verify_domain_links(
        self,
        domain_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Run live link verification across all submitted/live backlinks, won prospects, and saved profiles."""
        async with self._uow_factory() as uow:
            domain_row = await uow.target_domains.get_by_id(domain_id)
            if domain_row is None:
                raise NotFoundError(f"TargetDomain #{domain_id} not found")
            dom = str(domain_row["domain"])
            prospects = await uow.prospects.list_by_target_domain(domain_id, dom, limit=100)
            actions = await uow.backlinks.list_by_target_domain(domain_id, dom, limit=100)
            creds, _ = await uow.portal_credentials.list_filtered(
                target_domain_id=domain_id, limit=100, offset=0
            )

        results: dict[str, Any] = {"actions": [], "prospects": [], "credentials": []}

        if self._discovery is not None:
            for a in actions:
                if a.get("status") in {
                    BacklinkActionStatus.SUBMITTED.value,
                    BacklinkActionStatus.VERIFIED_LIVE.value,
                }:
                    res = await self._discovery.verify_backlink_action_link(
                        int(a["id"]),
                        force=True,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        correlation_id=correlation_id,
                    )
                    results["actions"].append(res)

            for p in prospects:
                if p.get("status") == ProspectStatus.WON.value:
                    res = await self._discovery.verify_won_prospect_link(
                        int(p["id"]),
                        force=True,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        correlation_id=correlation_id,
                    )
                    results["prospects"].append(res)

        if self._credentials is not None:
            for c in creds:
                if c.get("profile_url") or c.get("portal_url"):
                    res = await self._credentials.verify_credential(
                        int(c["id"]),
                        run_live_link_check=True,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        correlation_id=correlation_id,
                    )
                    results["credentials"].append(res)

        async with self._uow_factory() as uow:
            refreshed = await uow.target_domains.recompute_link_counts(domain_id)
            if refreshed is not None:
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "target_domain.updated", "payload": refreshed},
                )

        return {"domain": refreshed or domain_row, "results": results}

    async def resolve_prospect_domain(self, prospect_id: int) -> dict[str, Any]:
        """Resolve or backfill the parent TargetDomain for a prospect ID (used by workspace routing)."""
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
            if prospect is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")
            td_id = prospect.get("target_domain_id")
            if td_id is not None:
                td = await uow.target_domains.get_by_id(int(td_id))
                if td is not None:
                    return {
                        "prospect_id": prospect_id,
                        "target_domain_id": int(td["id"]),
                        "domain": str(td["domain"]),
                    }
            td = await ensure_target_domain_in_uow(
                uow,
                str(prospect.get("domain") or prospect["target_url"]),
                activity_at=utcnow(),
            )
            if td is None:
                raise ValidationError(f"Prospect #{prospect_id} has invalid domain")
            await uow.prospects.update_fields(prospect_id, target_domain_id=int(td["id"]))
        return {
            "prospect_id": prospect_id,
            "target_domain_id": int(td["id"]),
            "domain": str(td["domain"]),
        }

    async def classify_domain(
        self,
        domain_id: int,
        *,
        auth_state: str | None = None,
        auto_run_supported: bool | None = None,
        site_type: str | None = None,
        notes: str | None = None,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Update domain login/automation classification while blocking MCP self-promotion."""
        has_owner_scope = bool(
            {"admin:*", "dashboard:write", "outreach:approve"} & set(actor_scopes)
        )
        is_mcp_non_owner = ("agent:mcp" in actor_scopes) and not has_owner_scope

        norm_auth: str | None = None
        if auth_state is not None:
            norm_auth = str(auth_state).strip().lower()
            valid_auth = {item.value for item in SiteAuthState}
            if norm_auth not in valid_auth:
                raise ValidationError(f"Unsupported auth_state '{norm_auth}'")

        if is_mcp_non_owner:
            if norm_auth in {SiteAuthState.LOGGED_IN.value, SiteAuthState.PUBLIC_SUPPORTED.value}:
                raise PolicyDeniedError(
                    "OWNER_APPROVAL_REQUIRED",
                    "MCP agents cannot promote domains to logged_in or public_supported; owner approval required.",
                    status_code=403,
                )
            if auto_run_supported is True:
                raise PolicyDeniedError(
                    "OWNER_APPROVAL_REQUIRED",
                    "MCP agents cannot enable auto_run_supported=True; owner approval required.",
                    status_code=403,
                )
            if norm_auth is not None and norm_auth not in {
                SiteAuthState.LOGIN_REQUIRED.value,
                SiteAuthState.UNCLASSIFIED.value,
            }:
                raise PolicyDeniedError(
                    "OWNER_APPROVAL_REQUIRED",
                    f"MCP agents may only set login_required or unclassified (not '{norm_auth}').",
                    status_code=403,
                )

        if site_type is not None:
            st = str(site_type).strip()
            if st not in {item.value for item in TargetDomainSiteType}:
                raise ValidationError(f"Unsupported site_type '{st}'")
        else:
            st = None

        now = utcnow()
        updates: dict[str, Any] = {"auth_checked_at": now}
        if norm_auth is not None:
            updates["auth_state"] = norm_auth
            if norm_auth == SiteAuthState.BLOCKED.value:
                updates["auto_run_supported"] = False
                updates["status"] = TargetDomainStatus.SUPPRESSED.value
            elif norm_auth in {SiteAuthState.LOGIN_REQUIRED.value, SiteAuthState.UNCLASSIFIED.value}:
                if auto_run_supported is None:
                    updates["auto_run_supported"] = False
            elif norm_auth in {SiteAuthState.LOGGED_IN.value, SiteAuthState.PUBLIC_SUPPORTED.value}:
                updates["blocked_reason"] = None
                if auto_run_supported is None:
                    updates["auto_run_supported"] = True
        if auto_run_supported is not None:
            if norm_auth == SiteAuthState.BLOCKED.value:
                updates["auto_run_supported"] = False
            else:
                updates["auto_run_supported"] = bool(auto_run_supported)
        if st is not None:
            updates["site_type"] = st
        if notes is not None:
            updates["notes"] = notes

        async with self._uow_factory() as uow:
            before = await uow.target_domains.get_by_id(domain_id)
            if before is None:
                raise NotFoundError(f"TargetDomain #{domain_id} not found")
            if before.get("auth_state") == SiteAuthState.BLOCKED.value and norm_auth not in {
                None,
                SiteAuthState.BLOCKED.value,
            }:
                if not has_owner_scope:
                    raise PolicyDeniedError(
                        "OWNER_APPROVAL_REQUIRED",
                        "Only owner principals may unblock a suppressed domain; use /restore.",
                        status_code=403,
                    )
            after = await uow.target_domains.update_fields(domain_id, **updates)
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="target_domain.classified",
                entity_type="target_domain",
                entity_id=domain_id,
                before=before,
                after=after,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "target_domain.updated", "payload": after})
        return after

    async def omit_and_discard_domain(
        self,
        *,
        domain_id: int | None = None,
        domain_or_url: str | None = None,
        reason: str = SuppressionReason.IP_BLOCKED.value,
        notes: str | None = None,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Suppress & discard an IP-blocked or unwanted domain, cancelling queued jobs and closing open tabs."""
        norm_reason = str(reason or SuppressionReason.IP_BLOCKED.value).strip().lower()
        valid_reasons = {item.value for item in SuppressionReason}
        if norm_reason not in valid_reasons:
            raise ValidationError(f"Unsupported suppression/omit reason '{norm_reason}'")

        now = utcnow()
        clean_dom: str = ""
        target_domain_id: int = 0
        cancelled_draft_ids: list[int] = []
        rejected_action_ids: list[int] = []
        disqualified_prospects = 0
        cancelled_jobs = 0

        async with self._uow_factory() as uow:
            td_row: dict[str, Any] | None = None
            if domain_id is not None:
                td_row = await uow.target_domains.get_by_id(domain_id)
                if td_row is None:
                    raise NotFoundError(f"TargetDomain #{domain_id} not found")
                clean_dom = str(td_row["domain"])
                target_domain_id = int(td_row["id"])
            else:
                clean_dom = canonical_domain(str(domain_or_url or ""))
                if not clean_dom:
                    raise ValidationError("Provide domain_id or valid domain_or_url to omit")
                td_row = await ensure_target_domain_in_uow(uow, clean_dom, activity_at=now)
                assert td_row is not None
                target_domain_id = int(td_row["id"])

            sup_entry, _ = await uow.suppression.upsert_entry(
                entry_type=SuppressionEntryType.DOMAIN.value,
                value=clean_dom,
                reason=norm_reason,
                source_ref=f"domain:{target_domain_id}:{actor_id}",
                update_existing_reason=True,
            )

            existing_notes = str(td_row.get("notes") or "").strip()
            note_line = f"[Omitted ({norm_reason}) by {actor_id} @ {now.isoformat()}]"
            if notes and notes.strip():
                note_line = f"{note_line} {notes.strip()}"
            merged_notes = f"{existing_notes}\n{note_line}".strip() if existing_notes else note_line

            updated_td = await uow.target_domains.update_fields(
                target_domain_id,
                status=TargetDomainStatus.SUPPRESSED.value,
                auth_state=SiteAuthState.BLOCKED.value,
                auto_run_supported=False,
                blocked_reason=norm_reason,
                auth_checked_at=now,
                notes=merged_notes,
            )
            assert updated_td is not None

            prospects = await uow.prospects.list_by_target_domain(
                target_domain_id, clean_dom, limit=500
            )
            prospect_ids = [int(p["id"]) for p in prospects]
            if prospect_ids:
                p_upd = await uow.session.execute(
                    update(Prospect)
                    .where(
                        Prospect.id.in_(prospect_ids),
                        Prospect.status.notin_(
                            [ProspectStatus.WON.value, ProspectStatus.DISQUALIFIED.value]
                        ),
                    )
                    .values(status=ProspectStatus.DISQUALIFIED.value, updated_at=now)
                )
                disqualified_prospects = int(getattr(p_upd, "rowcount", 0) or 0)

                draft_rows = (
                    await uow.session.execute(
                        select(Draft.id).where(
                            Draft.prospect_id.in_(prospect_ids),
                            Draft.status.in_(
                                [
                                    DraftStatus.PENDING.value,
                                    DraftStatus.APPROVED.value,
                                    DraftStatus.QUEUED_SEND.value,
                                ]
                            ),
                        )
                    )
                ).all()
                cancelled_draft_ids = [int(r[0]) for r in draft_rows]
                if cancelled_draft_ids:
                    await uow.session.execute(
                        update(Draft)
                        .where(Draft.id.in_(cancelled_draft_ids))
                        .values(status=DraftStatus.CANCELLED.value, updated_at=now)
                    )

            actions = await uow.backlinks.list_by_target_domain(
                target_domain_id, clean_dom, limit=500
            )
            open_action_statuses = {
                BacklinkActionStatus.DISCOVERED.value,
                BacklinkActionStatus.PENDING_APPROVAL.value,
                BacklinkActionStatus.APPROVED.value,
                BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                BacklinkActionStatus.FAILED.value,
            }
            rejected_action_ids = [
                int(a["id"]) for a in actions if str(a.get("status") or "") in open_action_statuses
            ]
            if rejected_action_ids:
                await uow.session.execute(
                    update(BacklinkAction)
                    .where(BacklinkAction.id.in_(rejected_action_ids))
                    .values(
                        status=BacklinkActionStatus.REJECTED.value,
                        needs_human_reason=norm_reason[:80],
                        updated_at=now,
                    )
                )

            cancelled_jobs = await uow.jobs.cancel_queued_for_domain_entities(
                draft_ids=cancelled_draft_ids,
                action_ids=rejected_action_ids,
            )

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="target_domain.omitted",
                entity_type="target_domain",
                entity_id=target_domain_id,
                before=td_row,
                after={
                    "domain": clean_dom,
                    "reason": norm_reason,
                    "disqualified_prospects": disqualified_prospects,
                    "cancelled_drafts": len(cancelled_draft_ids),
                    "rejected_actions": len(rejected_action_ids),
                    "cancelled_jobs": cancelled_jobs,
                },
            )
            await uow.outbox.emit(
                "ws.broadcast", {"type": "target_domain.updated", "payload": updated_td}
            )

        cancel_requested = 0
        closed_tabs: list[str] = []
        if self._shared_browser is not None:
            cancel_requested = await self._shared_browser.request_cancel_if_running(
                action_ids=set(rejected_action_ids),
                domain=clean_dom,
            )
            closed_tabs = await self._shared_browser.close_tabs_for_domain(
                clean_dom, actor_id=actor_id
            )

        return {
            "domain": updated_td,
            "suppression": sup_entry,
            "disqualified_prospects": disqualified_prospects,
            "cancelled_drafts": len(cancelled_draft_ids),
            "rejected_actions": len(rejected_action_ids),
            "cancelled_jobs": cancelled_jobs,
            "cancel_requested": cancel_requested,
            "closed_tabs": closed_tabs,
        }

    async def restore_omitted_domain(
        self,
        domain_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Owner-only restore removing suppression and resetting domain from blocked -> unclassified."""
        has_owner_scope = bool(
            {"admin:*", "dashboard:write", "outreach:approve"} & set(actor_scopes)
        )
        if not has_owner_scope or "agent:mcp" in actor_scopes and not ({"admin:*", "outreach:approve"} & set(actor_scopes)):
            raise PolicyDeniedError(
                "OWNER_APPROVAL_REQUIRED",
                "Only owner principals may restore an omitted/blocked domain.",
                status_code=403,
            )

        now = utcnow()
        async with self._uow_factory() as uow:
            before = await uow.target_domains.get_by_id(domain_id)
            if before is None:
                raise NotFoundError(f"TargetDomain #{domain_id} not found")
            dom = str(before["domain"])
            suppression_removed = await uow.suppression.delete_by_value(dom)
            next_status = (
                TargetDomainStatus.WON.value
                if int(before.get("links_live_count") or 0) > 0
                else TargetDomainStatus.ACTIVE.value
            )
            after = await uow.target_domains.update_fields(
                domain_id,
                status=next_status,
                auth_state=SiteAuthState.UNCLASSIFIED.value,
                auto_run_supported=False,
                blocked_reason=None,
                auth_checked_at=now,
            )
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="target_domain.restored",
                entity_type="target_domain",
                entity_id=domain_id,
                before=before,
                after={**after, "suppression_removed": suppression_removed},
            )
            await uow.outbox.emit(
                "ws.broadcast", {"type": "target_domain.updated", "payload": after}
            )
        return {"domain": after, "suppression_removed": suppression_removed}
