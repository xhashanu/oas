"""Idempotent outreach send pipeline, staggered pacing, warmup tracking, and bounce breaker."""

from __future__ import annotations

import json
import random
import secrets
from datetime import UTC, datetime, timedelta
from email.utils import make_msgid
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    WARMUP_CAPS,
    AccountRole,
    AccountStatus,
    DraftStatus,
    EmailVerificationStatus,
    ProspectStatus,
    SuppressionEntryType,
    SuppressionReason,
    WarmupPhase,
)
from oas.domain.errors import (
    ConflictError,
    ExternalRateLimitError,
    NotFoundError,
    PolicyDeniedError,
    QuietHoursError,
    ValidationError,
    WorkspaceAuthError,
)
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.infra.gmail_client import WorkspaceApiClient
from oas.observability import EMAILS_SENT_TOTAL, GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService
from oas.services.domain_prospect_service import ensure_target_domain_in_uow
from oas.services.draft_service import UNSUBSCRIBE_URL_PLACEHOLDER

if TYPE_CHECKING:
    from oas.services.email_verification_service import EmailVerificationService


WARMUP_GRADUATION_RULES: dict[WarmupPhase, tuple[WarmupPhase, int, int, float]] = {
    WarmupPhase.WEEK_1: (WarmupPhase.WEEK_2, 7, 25, 2.0),
    WarmupPhase.WEEK_2: (WarmupPhase.WEEK_3_PLUS, 14, 100, 2.0),
}


def _parse_verif_status(raw: Any) -> EmailVerificationStatus:
    try:
        return EmailVerificationStatus(str(raw or "guess"))
    except ValueError:
        return EmailVerificationStatus.GUESS


def _mx_family(mx_provider: str | None) -> str:
    val = str(mx_provider or "").strip().lower()
    if val in {"google_workspace", "microsoft_365", "zoho", "fastmail", "proofpoint_mimecast"}:
        return val
    return "other"


def _next_quiet_hours_end_utc(
    *,
    tz_name: str,
    end_hour: int,
    jitter_seconds: int = 120,
) -> datetime:
    """Compute next occurrence of end_hour in tz_name, returned as naive UTC datetime."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(UTC).astimezone(tz)
    target_local = now_local.replace(hour=end_hour, minute=0, second=0, microsecond=0)
    if target_local <= now_local:
        target_local = target_local + timedelta(days=1)
    target_local = target_local + timedelta(seconds=jitter_seconds)
    return target_local.astimezone(UTC).replace(tzinfo=None)


def _normalize_reply_subject(subject: str) -> str:
    cleaned = subject.strip()
    if cleaned.lower().startswith("re:"):
        return cleaned
    return f"Re: {cleaned}" if cleaned else "Re: (no subject)"


def _validate_clean_header(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if "\r" in value or "\n" in value:
        raise ValidationError(f"Header '{field}' must not contain CR or LF characters")
    return value.strip()


def _render_body_with_unsubscribe(body_text: str, unsubscribe_url: str) -> str:
    if UNSUBSCRIBE_URL_PLACEHOLDER in body_text:
        return body_text.replace(UNSUBSCRIBE_URL_PLACEHOLDER, unsubscribe_url)
    if unsubscribe_url in body_text:
        return body_text
    return f"{body_text.rstrip()}\n\nUnsubscribe instantly: {unsubscribe_url}"


class OutreachService:
    """Enforces pre-send guardrails, staggered scheduling, and 3-phase Gmail API dispatch."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        config_service: ConfigService,
        gmail_client: WorkspaceApiClient,
        email_verifier: EmailVerificationService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service
        self._gmail = gmail_client
        self._email_verifier = email_verifier

    async def enqueue_approved_sends(
        self,
        *,
        account_label: str = "auto",
        limit: int = 5,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
        idempotency_prefix: str | None = None,
    ) -> dict[str, Any]:
        """Transition approved drafts -> queued_send and stagger send_email jobs (90-180s).

        When ``account_label == "auto"``, rotates across all active outreach/both accounts
        by MX-provider affinity, lowest 7d bounce rate, and remaining 24h capacity, while
        pinning step > 1 follow-up drafts to Step 1's mailbox.
        """
        cfg = await self._config_service.get_runtime_config()
        if cfg.outbound_paused:
            raise PolicyDeniedError(
                "OUTBOUND_PAUSED", cfg.pause_reason or "Global outbound is paused"
            )

        now = utcnow()
        since_24h = now - timedelta(hours=24)
        since_7d = now - timedelta(days=7)
        clean_label = account_label.strip()
        is_auto = clean_label.lower() == "auto"

        async with self._uow_factory() as uow:
            pool_accounts: list[dict[str, Any]] = []
            if not is_auto:
                acct = await uow.workspaces.get_by_label(clean_label)
                if acct is None:
                    raise NotFoundError(f"Workspace account '{clean_label}' not found")
                if acct.account_role == AccountRole.WORKSPACE_OPS.value:
                    raise PolicyDeniedError(
                        "ACCOUNT_ROLE_FORBIDDEN",
                        f"Workspace account '{clean_label}' has role 'workspace_ops' and cannot send outreach",
                    )
                if acct.status != AccountStatus.ACTIVE.value:
                    raise PolicyDeniedError(
                        "WORKSPACE_ACCOUNT_INACTIVE",
                        f"Workspace account '{clean_label}' status is '{acct.status}'",
                    )
                raw_accounts = [acct]
            else:
                raw_accounts = [
                    a
                    for a in await uow.workspaces.list_active_syncable()
                    if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                ]
                if not raw_accounts:
                    raise NotFoundError("No active outreach workspace accounts found")

            tripped_reasons: list[str] = []
            for acct in raw_accounts:
                sent_24h = await uow.outreach.count_sent_since(
                    workspace_account_id=acct.id, since=since_24h
                )
                bounced_7d, total_7d = await uow.outreach.bounce_stats_since(acct.id, since_7d)
                bounce_pct = (bounced_7d / total_7d * 100.0) if total_7d > 0 else 0.0
                if bounce_pct >= cfg.bounce_rate_breaker_pct:
                    reason = (
                        f"Auto-paused: 7d bounce rate {bounce_pct:.2f}% >= "
                        f"{cfg.bounce_rate_breaker_pct:.2f}% on '{acct.label}'"
                    )
                    tripped_reasons.append(reason)
                    if not is_auto:
                        await uow.config.set_keys(
                            {"outbound_paused": True, "pause_reason": reason},
                            actor_id="system:circuit_breaker",
                        )
                        raise PolicyDeniedError(
                            "BOUNCE_CIRCUIT_BREAKER",
                            f"Bounce rate {bounce_pct:.2f}% tripped breaker",
                        )
                    await uow.workspaces.update_fields(acct.id, status=AccountStatus.PAUSED.value)
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "critical",
                            "title": f"Account '{acct.label}' Paused by Bounce Breaker",
                            "details": reason,
                        },
                    )
                    continue

                hard_ceiling = 500 if acct.is_trial_account else 2000
                effective_cap = min(acct.daily_cap, hard_ceiling)
                remaining = max(0, effective_cap - sent_24h)
                acct_intel = await uow.domain_intel.get_by_domain(acct.domain)
                sender_mx = (
                    str(acct_intel["mx_provider"])
                    if acct_intel and acct_intel.get("mx_provider")
                    else "google_workspace"
                )
                pool_accounts.append(
                    {
                        "acct": acct,
                        "effective_cap": effective_cap,
                        "remaining": remaining,
                        "bounce_pct": bounce_pct,
                        "sender_mx": sender_mx,
                    }
                )

            if is_auto and not pool_accounts:
                if tripped_reasons:
                    await uow.config.set_keys(
                        {"outbound_paused": True, "pause_reason": tripped_reasons[0]},
                        actor_id="system:circuit_breaker",
                    )
                    raise PolicyDeniedError("BOUNCE_CIRCUIT_BREAKER", tripped_reasons[0])
                return {
                    "enqueued": 0,
                    "job_ids": [],
                    "draft_ids": [],
                    "skipped_unverified": 0,
                    "mode": "auto",
                    "account_assignments": {},
                    "reason": "No healthy active outreach accounts available",
                }

            total_remaining = sum(int(entry["remaining"]) for entry in pool_accounts)
            batch_limit = min(limit, total_remaining)
            if batch_limit <= 0:
                return {
                    "enqueued": 0,
                    "job_ids": [],
                    "draft_ids": [],
                    "skipped_unverified": 0,
                    "mode": "auto" if is_auto else "single",
                    "account_assignments": {},
                    "reason": "Rolling 24h cap reached",
                }

            if not is_auto:
                primary = pool_accounts[0]["acct"]
                candidates = await uow.drafts.list_approved_for_domain(
                    primary.domain, limit=batch_limit
                )
                if len(candidates) < batch_limit and primary.domain != self._settings.site_domain:
                    site_domain_owner = any(
                        a.domain == self._settings.site_domain
                        and a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                        for a in await uow.workspaces.list_active_syncable()
                    )
                    if not site_domain_owner:
                        extra = await uow.drafts.list_approved_for_domain(
                            self._settings.site_domain, limit=batch_limit - len(candidates)
                        )
                        candidates.extend(extra)
            else:
                eligible_domains = list(
                    dict.fromkeys(
                        [entry["acct"].domain for entry in pool_accounts]
                        + [self._settings.site_domain]
                    )
                )
                # Over-fetch slightly so pinned/unverified skips don't starve batch_limit
                candidates = await uow.drafts.list_approved_for_domains(
                    eligible_domains, limit=min(batch_limit * 3, 200)
                )

            latest_by_acct = await uow.jobs.get_latest_scheduled_at_by_account("send_email")
            cursor_by_acct: dict[int, datetime] = {}
            had_existing_by_acct: dict[int, bool] = {}
            for entry in pool_accounts:
                aid = int(entry["acct"].id)
                existing_ts = latest_by_acct.get(aid)
                cursor_by_acct[aid] = max(now, existing_ts) if existing_ts else now
                had_existing_by_acct[aid] = existing_ts is not None

            pool_by_id = {int(entry["acct"].id): entry for entry in pool_accounts}
            account_assignments: dict[str, int] = {}
            job_ids: list[int] = []
            draft_ids: list[int] = []
            skipped_unverified = 0

            for draft in candidates:
                if len(job_ids) >= batch_limit:
                    break
                # Re-verify suppression and verification gate before queuing
                prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
                if prospect is None or not prospect.get("contact_email"):
                    continue
                email_norm = str(prospect["contact_email"]).strip().lower()
                sup = await uow.suppression.find_matching_values(email_norm)
                sup |= await uow.suppression.find_matching_values(str(prospect["domain"]))
                if sup:
                    continue

                verif_status = _parse_verif_status(prospect.get("email_verification_status"))
                verif_gate = GuardrailPolicyEngine._eval_email_verification(
                    PolicyContext(
                        target_domain=str(prospect.get("domain") or ""),
                        email_verification_status=verif_status,
                        contact_source=str(prospect.get("contact_source") or "unknown"),
                        contact_confidence=float(prospect.get("contact_confidence") or 0.0),
                        email_mx_provider=prospect.get("email_mx_provider"),
                        email_is_catch_all=prospect.get("email_is_catch_all"),
                        deliverability_score=float(prospect.get("deliverability_score") or 0.0),
                        email_verifier_api_configured=bool(
                            self._settings.reoon_api_key
                            or self._settings.zerobounce_api_key
                            or self._settings.emailverify_api_key
                        ),
                    ),
                    cfg,
                )
                if not verif_gate.allowed:
                    skipped_unverified += 1
                    continue

                selected_entry: dict[str, Any] | None = None
                if int(draft["step_number"]) > 1:
                    step1_row = await uow.outreach.get_step1_thread(int(draft["prospect_id"]))
                    if step1_row and step1_row.get("workspace_account_id") is not None:
                        pinned_id = int(step1_row["workspace_account_id"])
                        pinned_entry = pool_by_id.get(pinned_id)
                        if pinned_entry is None or int(pinned_entry["remaining"]) <= 0:
                            # Never split a Gmail thread across different mailboxes
                            continue
                        selected_entry = pinned_entry

                if selected_entry is None:
                    avail = [e for e in pool_accounts if int(e["remaining"]) > 0]
                    if not avail:
                        break
                    rec_mx = prospect.get("email_mx_provider")
                    if not rec_mx:
                        rec_intel = await uow.domain_intel.get_by_domain(str(prospect["domain"]))
                        rec_mx = rec_intel.get("mx_provider") if rec_intel else None
                    rec_family = _mx_family(str(rec_mx) if rec_mx else None)

                    target_domain = str(draft["sender_domain"])

                    def _score_account(
                        entry: dict[str, Any],
                        *,
                        target_family: str = rec_family,
                        expected_domain: str = target_domain,
                    ) -> tuple[int, int, float, float, int]:
                        acct_obj = entry["acct"]
                        mx_match = (
                            1
                            if target_family != "other"
                            and _mx_family(entry["sender_mx"]) == target_family
                            else 0
                        )
                        dom_match = 1 if acct_obj.domain == expected_domain else 0
                        headroom_ratio = int(entry["remaining"]) / max(
                            1, int(entry["effective_cap"])
                        )
                        return (
                            mx_match,
                            dom_match,
                            -float(entry["bounce_pct"]),
                            headroom_ratio,
                            -int(acct_obj.id),
                        )

                    selected_entry = max(avail, key=_score_account)

                selected_acct = selected_entry["acct"]
                selected_id = int(selected_acct.id)

                if await uow.jobs.has_active_send_job_for_draft(int(draft["id"])):
                    continue

                transitioned = await uow.drafts.transition_status(
                    int(draft["id"]),
                    expected_status=DraftStatus.APPROVED.value,
                    new_status=DraftStatus.QUEUED_SEND.value,
                    workspace_account_id=selected_id,
                    sender_domain=selected_acct.domain,
                )
                if transitioned is None:
                    continue

                selected_entry["remaining"] = int(selected_entry["remaining"]) - 1
                acct_count = account_assignments.get(selected_acct.label, 0)
                if acct_count > 0 or had_existing_by_acct[selected_id]:
                    jitter = random.randint(cfg.min_send_gap_seconds, cfg.max_send_gap_seconds)
                    cursor_by_acct[selected_id] = cursor_by_acct[selected_id] + timedelta(
                        seconds=jitter
                    )

                idem_key = (
                    f"{idempotency_prefix}:draft:{draft['id']}"
                    if idempotency_prefix
                    else None
                )
                job, _created = await uow.jobs.enqueue(
                    job_type="send_email",
                    payload_json=json.dumps(
                        {"draft_id": draft["id"], "account_id": selected_id}
                    ),
                    priority=70,
                    scheduled_at=cursor_by_acct[selected_id],
                    max_attempts=3,
                    idempotency_key=idem_key,
                )
                job_ids.append(int(job["id"]))
                draft_ids.append(int(draft["id"]))
                account_assignments[selected_acct.label] = acct_count + 1

            audit_entity_id = (
                int(pool_accounts[0]["acct"].id) if not is_auto else "auto"
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="outreach.batch_queued",
                entity_type="workspace_account",
                entity_id=audit_entity_id,
                after={
                    "mode": "auto" if is_auto else "single",
                    "job_ids": job_ids,
                    "draft_ids": draft_ids,
                    "account_assignments": account_assignments,
                },
            )

        return {
            "enqueued": len(job_ids),
            "job_ids": job_ids,
            "draft_ids": draft_ids,
            "skipped_unverified": skipped_unverified,
            "mode": "auto" if is_auto else "single",
            "account_assignments": account_assignments,
        }

    async def execute_send_job(
        self,
        *,
        draft_id: int,
        account_id: int | None = None,
        direct_send: bool = False,
        override_warmup: bool = False,
        actor_id: str = "worker",
        actor_scopes: set[str] | None = None,
        correlation_id: str = "send-job",
    ) -> dict[str, Any]:
        """Execute 3-phase idempotent Gmail API dispatch with rolling 24h guardrails."""
        cfg = await self._config_service.get_runtime_config()
        now = utcnow()
        since_24h = now - timedelta(hours=24)
        since_7d = now - timedelta(days=7)
        expected_draft_state = (
            DraftStatus.APPROVED.value if direct_send else DraftStatus.QUEUED_SEND.value
        )

        # --- Phase 0: Pre-send 30-day stale re-verification outside claim TX ---
        if cfg.require_verified_to_send and self._email_verifier is not None:
            async with self._uow_factory() as uow:
                pre_draft = await uow.drafts.get_by_id(draft_id)
                pre_prospect = (
                    await uow.prospects.get_by_id(int(pre_draft["prospect_id"]))
                    if pre_draft is not None
                    else None
                )
            if pre_draft is not None and pre_prospect is not None and pre_prospect.get("contact_email"):
                pre_status = _parse_verif_status(pre_prospect.get("email_verification_status"))
                verified_at = pre_prospect.get("email_verified_at")
                stale_cutoff = now - timedelta(days=self._settings.verify_cache_ttl_days)
                is_stale = (
                    pre_status == EmailVerificationStatus.VERIFIED
                    and (verified_at is None or verified_at < stale_cutoff)
                )
                if is_stale:
                    refreshed = await self._email_verifier.verify_prospect(
                        int(pre_prospect["id"]),
                        force=True,
                        actor_id=actor_id,
                        actor_scope="worker:reverify",
                        correlation_id=correlation_id,
                    )
                    new_verif = _parse_verif_status(
                        refreshed["prospect"].get("email_verification_status")
                    )
                    if new_verif == EmailVerificationStatus.INVALID:
                        return {
                            "skipped": True,
                            "reason": "invalid_after_reverification",
                            "draft_id": draft_id,
                            "prospect_id": int(pre_prospect["id"]),
                        }

        # --- Phase 1: Atomic DB Reservation + Guardrail Check ---
        async with self._uow_factory() as uow:
            draft = await uow.drafts.get_by_id(draft_id)
            if draft is None:
                raise NotFoundError(f"Draft #{draft_id} not found")
            existing_sent = await uow.outreach.get_by_draft_id(draft_id)
            if existing_sent is not None and existing_sent["status"] != "failed":
                reconciled = await self._reconcile_existing_email_row(
                    uow,
                    draft=draft,
                    existing_sent=existing_sent,
                    actor_id=actor_id,
                    correlation_id=correlation_id,
                    now=now,
                )
                if reconciled is not None:
                    return reconciled

            prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
            if prospect is None or not prospect.get("contact_email"):
                raise ConflictError(f"Draft #{draft_id} prospect missing contact_email")

            acct = None
            assigned_acct_id = draft.get("workspace_account_id")
            if account_id is not None:
                if assigned_acct_id is not None and int(assigned_acct_id) != int(account_id):
                    raise ConflictError(
                        f"Draft #{draft_id} assigned to workspace account #{assigned_acct_id}, "
                        f"cannot dispatch via #{account_id}"
                    )
                acct = await uow.workspaces.get_by_id(account_id)
            elif assigned_acct_id is not None:
                acct = await uow.workspaces.get_by_id(int(assigned_acct_id))
            else:
                outreach_candidates = [
                    cand
                    for cand in await uow.workspaces.list_active_syncable()
                    if cand.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                ]
                domain_matches = [
                    cand for cand in outreach_candidates if cand.domain == draft["sender_domain"]
                ]
                pool = domain_matches or (
                    outreach_candidates
                    if draft["sender_domain"] == self._settings.site_domain
                    else []
                )
                for cand in pool:
                    cand_sent = await uow.outreach.count_sent_since(
                        workspace_account_id=cand.id, since=since_24h
                    )
                    cand_limit = min(cand.daily_cap, 500 if cand.is_trial_account else 2000)
                    if cand_sent < cand_limit:
                        acct = cand
                        break
                if acct is None and pool:
                    acct = pool[0]
            if acct is None:
                raise NotFoundError(
                    f"No active outreach workspace account found for domain '{draft['sender_domain']}'"
                )

            to_email = str(prospect["contact_email"]).strip().lower()
            recipient_domain = str(prospect["domain"]).strip().lower()
            sup = await uow.suppression.find_matching_values(to_email)
            sup |= await uow.suppression.find_matching_values(recipient_domain)

            sent_24h = await uow.outreach.count_sent_since(
                workspace_account_id=acct.id, since=since_24h
            )
            bounced_7d, total_7d = await uow.outreach.bounce_stats_since(acct.id, since_7d)
            bounce_pct = (bounced_7d / total_7d * 100.0) if total_7d > 0 else 0.0

            now_local_hour = datetime.now(UTC).astimezone(ZoneInfo(self._settings.goal_timezone)).hour
            verif_status = _parse_verif_status(prospect.get("email_verification_status"))

            decision = GuardrailPolicyEngine.evaluate(
                "outreach.send",
                PolicyContext(
                    actor_id=actor_id,
                    actor_scopes=actor_scopes or set(),
                    target_email=to_email,
                    target_domain=recipient_domain,
                    suppressed_values=sup,
                    draft_status=DraftStatus(draft["status"]),
                    draft_approved_by=draft.get("approved_by"),
                    direct_send=direct_send,
                    override_warmup=override_warmup,
                    email_verification_status=verif_status,
                    email_verified_at=prospect.get("email_verified_at"),
                    contact_source=str(prospect.get("contact_source") or "unknown"),
                    contact_confidence=float(prospect.get("contact_confidence") or 0.0),
                    email_mx_provider=prospect.get("email_mx_provider"),
                    email_is_catch_all=prospect.get("email_is_catch_all"),
                    deliverability_score=float(prospect.get("deliverability_score") or 0.0),
                    email_verifier_api_configured=bool(
                        self._settings.reoon_api_key
                        or self._settings.zerobounce_api_key
                        or self._settings.emailverify_api_key
                    ),
                    now_local_hour=now_local_hour,
                    account_role=AccountRole(acct.account_role),
                    account_status=AccountStatus(acct.status),
                    account_daily_cap=acct.daily_cap,
                    account_is_trial=acct.is_trial_account,
                    account_sent_last_24h=sent_24h,
                    account_bounce_rate_7d_pct=bounce_pct,
                ),
                cfg,
            )
            if not decision.allowed:
                if decision.code == "QUIET_HOURS_ACTIVE":
                    jitter = random.randint(60, 300)
                    next_utc = _next_quiet_hours_end_utc(
                        tz_name=self._settings.goal_timezone,
                        end_hour=cfg.quiet_hours_end_hour,
                        jitter_seconds=jitter,
                    )
                    raise QuietHoursError(decision.reason, next_eligible_at=next_utc)
                GUARDRAIL_DENIALS_TOTAL.labels(action="outreach.send", code=decision.code).inc()
                if decision.trip_circuit_breaker:
                    await uow.config.set_keys(
                        {"outbound_paused": True, "pause_reason": decision.reason},
                        actor_id="system:circuit_breaker",
                    )
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "critical",
                            "title": "Bounce Circuit Breaker Tripped",
                            "details": decision.reason,
                        },
                    )
                raise PolicyDeniedError(decision.code, decision.reason)

            claimed = await uow.drafts.transition_status(
                draft_id,
                expected_status=expected_draft_state,
                new_status=DraftStatus.SENDING.value,
            )
            if claimed is None:
                raise ConflictError(
                    f"Draft #{draft_id} could not be claimed from '{expected_draft_state}'"
                )

            existing_sent = await uow.outreach.get_by_draft_id(draft_id)
            message_id = make_msgid(domain=acct.domain)
            unsubscribe_token = (
                str(existing_sent["unsubscribe_token"])
                if existing_sent is not None
                else secrets.token_urlsafe(24)
            )
            step1_row = (
                await uow.outreach.get_step1_thread(int(draft["prospect_id"]))
                if int(draft["step_number"]) > 1
                else None
            )
            thread_id = str(step1_row["thread_id"]) if step1_row else message_id
            in_reply_to = str(step1_row["message_id"]) if step1_row else None
            gmail_thread_id = str(step1_row["gmail_thread_id"]) if step1_row and step1_row.get("gmail_thread_id") else None

            td = await ensure_target_domain_in_uow(uow, recipient_domain)
            reserved = await uow.outreach.reserve_send(
                target_domain_id=int(td["id"]) if td else None,
                draft_id=draft_id,
                prospect_id=int(draft["prospect_id"]),
                workspace_account_id=acct.id,
                step_number=int(draft["step_number"]),
                template_variant=str(draft.get("template_variant") or "default"),
                sender_domain=acct.domain,
                from_email=acct.email_address,
                to_email=to_email,
                recipient_domain=recipient_domain,
                subject=str(draft["subject"]),
                message_id=message_id,
                unsubscribe_token=unsubscribe_token,
                thread_id=thread_id,
            )
            if reserved is None:
                raise ConflictError(f"Draft #{draft_id} already has a non-retryable emails_sent row")

            email_id = int(reserved["id"])
            acct_from_name = acct.from_name
            acct_from_email = acct.email_address
            acct_id_val = acct.id

        # --- Phase 2: Network Dispatch outside DB transaction ---
        unsubscribe_url = f"{self._settings.public_base_url.rstrip('/')}/u/{unsubscribe_token}"
        unsubscribe_email = self._settings.unsubscribe_email or acct_from_email
        final_body = _render_body_with_unsubscribe(str(draft["body_text"]), unsubscribe_url)

        try:
            send_result = await self._gmail.send_message(
                account_id=acct_id_val,
                from_name=acct_from_name,
                from_email=acct_from_email,
                to_email=to_email,
                subject=str(draft["subject"]),
                body_text=final_body,
                body_html=draft.get("body_html"),
                message_id=message_id,
                unsubscribe_url=unsubscribe_url,
                unsubscribe_email=unsubscribe_email,
                in_reply_to=in_reply_to,
                references=in_reply_to,
                gmail_thread_id=gmail_thread_id,
            )
        except (ExternalRateLimitError, WorkspaceAuthError, httpx.HTTPError) as exc:
            is_permanent = False
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 400:
                body_low = exc.response.text.lower()
                if "invalid argument" in body_low or "invalid to header" in body_low:
                    is_permanent = True

            async with self._uow_factory() as uow:
                if is_permanent:
                    await uow.outreach.mark_bounced(
                        email_id, bounce_type="hard", diagnostic=str(exc)
                    )
                    await uow.suppression.upsert_entry(
                        entry_type=SuppressionEntryType.EMAIL.value,
                        value=to_email,
                        reason=SuppressionReason.HARD_BOUNCE.value,
                        source_ref=f"email:{email_id}",
                    )
                    await uow.drafts.transition_status(
                        draft_id,
                        expected_status=DraftStatus.SENDING.value,
                        new_status=DraftStatus.FAILED.value,
                    )
                    await uow.prospects.update_fields(
                        int(draft["prospect_id"]), status=ProspectStatus.SUPPRESSED.value
                    )
                else:
                    await uow.outreach.mark_failed(email_id, str(exc))
                    fallback_state = (
                        DraftStatus.APPROVED.value if direct_send else DraftStatus.QUEUED_SEND.value
                    )
                    await uow.drafts.transition_status(
                        draft_id,
                        expected_status=DraftStatus.SENDING.value,
                        new_status=fallback_state,
                    )
                EMAILS_SENT_TOTAL.labels(sender_domain=acct.domain, status="failed").inc()
            raise
        except Exception as exc:
            async with self._uow_factory() as uow:
                await uow.outreach.mark_failed(email_id, f"{type(exc).__name__}: {exc}")
                fallback_state = (
                    DraftStatus.APPROVED.value if direct_send else DraftStatus.QUEUED_SEND.value
                )
                await uow.drafts.transition_status(
                    draft_id,
                    expected_status=DraftStatus.SENDING.value,
                    new_status=fallback_state,
                )
                EMAILS_SENT_TOTAL.labels(sender_domain=acct.domain, status="failed").inc()
            raise

        # --- Phase 3: Finalization Transaction ---
        async with self._uow_factory() as uow:
            final_email = await uow.outreach.mark_sent(
                email_id,
                gmail_message_id=send_result["gmail_message_id"],
                gmail_thread_id=send_result["gmail_thread_id"],
            )
            await uow.drafts.transition_status(
                draft_id,
                expected_status=DraftStatus.SENDING.value,
                new_status=DraftStatus.SENT.value,
            )
            await uow.prospects.update_fields(
                int(draft["prospect_id"]), status=ProspectStatus.CONTACTED.value
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="outreach:send",
                action="outreach.sent",
                entity_type="emails_sent",
                entity_id=email_id,
                after={
                    "draft_id": draft_id,
                    "to_email": to_email,
                    "gmail_message_id": send_result["gmail_message_id"],
                    "gmail_thread_id": send_result["gmail_thread_id"],
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "outreach.sent", "payload": final_email},
            )
            await uow.api_cache.delete_by_prefix(f"gmail_list:{acct_id_val}:")
            EMAILS_SENT_TOTAL.labels(sender_domain=acct.domain, status="sent").inc()
        return dict(final_email or {})

    async def _reconcile_existing_email_row(
        self,
        uow: Any,
        *,
        draft: dict[str, Any],
        existing_sent: dict[str, Any],
        actor_id: str,
        correlation_id: str,
        now: datetime,
    ) -> dict[str, Any] | None:
        """Reconcile a pre-existing non-failed emails_sent row with draft/prospect state."""
        draft_id = int(draft["id"])
        email_id = int(existing_sent["id"])
        sent_status = str(existing_sent["status"])

        if sent_status == "sent":
            if draft["status"] != DraftStatus.SENT.value:
                await uow.drafts.transition_status(
                    draft_id,
                    expected_status=str(draft["status"]),
                    new_status=DraftStatus.SENT.value,
                )
            prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
            if prospect is not None and prospect.get("status") in {
                ProspectStatus.DISCOVERED.value,
                ProspectStatus.QUALIFIED.value,
                ProspectStatus.NEEDS_REVIEW.value,
            }:
                await uow.prospects.update_fields(
                    int(prospect["id"]), status=ProspectStatus.CONTACTED.value
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="outreach:send",
                action="outreach.reconciled_already_sent",
                entity_type="emails_sent",
                entity_id=email_id,
                after={"draft_id": draft_id, "previous_draft_status": draft["status"]},
            )
            await uow.commit()
            return {**existing_sent, "reconciled": True}

        if sent_status in {"bounced_hard", "bounced_soft"}:
            if draft["status"] != DraftStatus.FAILED.value:
                await uow.drafts.transition_status(
                    draft_id,
                    expected_status=str(draft["status"]),
                    new_status=DraftStatus.FAILED.value,
                )
            if sent_status == "bounced_hard":
                to_addr = str(existing_sent.get("to_email") or "").strip().lower()
                if to_addr:
                    await uow.suppression.upsert_entry(
                        entry_type=SuppressionEntryType.EMAIL.value,
                        value=to_addr,
                        reason=SuppressionReason.HARD_BOUNCE.value,
                        source_ref=f"email:{email_id}",
                    )
                await uow.prospects.update_fields(
                    int(draft["prospect_id"]), status=ProspectStatus.SUPPRESSED.value
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="outreach:send",
                action="outreach.reconciled_bounced",
                entity_type="emails_sent",
                entity_id=email_id,
                after={"draft_id": draft_id, "sent_status": sent_status},
            )
            await uow.commit()
            return {**existing_sent, "reconciled": True}

        if sent_status == "sending":
            created_at = existing_sent.get("created_at")
            is_stale = isinstance(created_at, datetime) and (
                now.replace(tzinfo=None) - created_at.replace(tzinfo=None)
            ) > timedelta(minutes=5)
            if draft["status"] == DraftStatus.QUEUED_SEND.value or is_stale:
                msg = (
                    "Orphaned in-flight send interrupted before completion; "
                    "verify Gmail Sent folder before re-approving"
                )
                await uow.outreach.mark_failed(email_id, msg)
                if draft["status"] != DraftStatus.FAILED.value:
                    await uow.drafts.transition_status(
                        draft_id,
                        expected_status=str(draft["status"]),
                        new_status=DraftStatus.FAILED.value,
                    )
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope="outreach:send",
                    action="outreach.reconciled_orphaned_sending",
                    entity_type="emails_sent",
                    entity_id=email_id,
                    after={"draft_id": draft_id, "previous_draft_status": draft["status"]},
                )
                await uow.commit()
                raise ConflictError(f"Draft #{draft_id} had an orphaned in-flight emails_sent row (marked failed)")
        return None

    async def evaluate_warmup_graduation(self, account_id: int) -> dict[str, Any]:
        """Evaluate phase-scoped active days, delivered volume, and 7d bounce (< 2.0%) for advancement."""
        cfg = await self._config_service.get_runtime_config()
        now = utcnow()
        since_7d = now - timedelta(days=7)

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")

            phase_since = acct.phase_started_at or acct.created_at
            active_days = await uow.outreach.count_active_sending_days(
                account_id, since=phase_since
            )
            delivered_in_phase = await uow.outreach.count_delivered_since(account_id, phase_since)
            bounced, total = await uow.outreach.bounce_stats_since(account_id, since_7d)
            bounce_pct = (bounced / total * 100.0) if total > 0 else 0.0
            current_phase = WarmupPhase(acct.warmup_phase)

            if cfg.outbound_paused:
                return {
                    "graduated": False,
                    "skipped": True,
                    "reason": "outbound_paused",
                    "account_id": account_id,
                    "label": acct.label,
                    "phase": current_phase.value,
                    "daily_cap": acct.daily_cap,
                    "active_days": active_days,
                    "delivered_in_phase": delivered_in_phase,
                    "bounce_rate_7d_pct": round(bounce_pct, 2),
                }

            if acct.status != AccountStatus.ACTIVE.value:
                return {
                    "graduated": False,
                    "skipped": True,
                    "reason": f"account_status:{acct.status}",
                    "account_id": account_id,
                    "label": acct.label,
                    "phase": current_phase.value,
                    "daily_cap": acct.daily_cap,
                    "active_days": active_days,
                    "delivered_in_phase": delivered_in_phase,
                    "bounce_rate_7d_pct": round(bounce_pct, 2),
                }

            rule = WARMUP_GRADUATION_RULES.get(current_phase)
            if rule is not None:
                next_phase, min_days, min_delivered, max_bounce_pct = rule
                if (
                    active_days >= min_days
                    and delivered_in_phase >= min_delivered
                    and bounce_pct < max_bounce_pct
                ):
                    new_cap = WARMUP_CAPS[next_phase]
                    await uow.workspaces.update_fields(
                        account_id,
                        warmup_phase=next_phase.value,
                        daily_cap=new_cap,
                        phase_started_at=now,
                    )
                    await uow.audit.record(
                        correlation_id="warmup-eval",
                        actor_id="system:warmup",
                        actor_scope="system",
                        action="warmup.graduated",
                        entity_type="workspace_account",
                        entity_id=account_id,
                        before={"phase": current_phase.value, "cap": acct.daily_cap},
                        after={"phase": next_phase.value, "cap": new_cap},
                    )
                    await uow.outbox.emit(
                        "ws.broadcast",
                        {
                            "type": "workspace.updated",
                            "payload": {
                                "id": account_id,
                                "label": acct.label,
                                "email_address": acct.email_address,
                                "previous_phase": current_phase.value,
                                "warmup_phase": next_phase.value,
                                "daily_cap": new_cap,
                                "phase_started_at": now.isoformat(),
                                "warmup_graduated": True,
                            },
                        },
                    )
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "info",
                            "title": f"Warmup Graduated: {acct.label}",
                            "details": (
                                f"{acct.email_address}: {current_phase.value} -> {next_phase.value} "
                                f"(daily cap {acct.daily_cap} -> {new_cap}; {active_days} active days, "
                                f"{delivered_in_phase} delivered, {round(bounce_pct, 2)}% 7d bounce)"
                            ),
                        },
                    )
                    return {
                        "graduated": True,
                        "account_id": account_id,
                        "label": acct.label,
                        "previous_phase": current_phase.value,
                        "phase": next_phase.value,
                        "daily_cap": new_cap,
                        "active_days": active_days,
                        "delivered_in_phase": delivered_in_phase,
                        "bounce_rate_7d_pct": round(bounce_pct, 2),
                    }

        return {
            "graduated": False,
            "account_id": account_id,
            "label": acct.label,
            "phase": current_phase.value,
            "daily_cap": acct.daily_cap,
            "active_days": active_days,
            "delivered_in_phase": delivered_in_phase,
            "bounce_rate_7d_pct": round(bounce_pct, 2),
        }

    async def evaluate_warmup_all(self, *, account_label: str | None = None) -> dict[str, Any]:
        """Evaluate warmup graduation across all active outreach/both Workspace accounts."""
        async with self._uow_factory() as uow:
            accounts = await uow.workspaces.list_all()

        eligible = [
            acct
            for acct in accounts
            if acct.status == AccountStatus.ACTIVE.value
            and acct.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
            and (not account_label or acct.label == account_label.strip())
        ]
        results: list[dict[str, Any]] = []
        for acct in eligible:
            results.append(await self.evaluate_warmup_graduation(acct.id))

        return {
            "evaluated": len(results),
            "graduated_count": sum(1 for r in results if r.get("graduated")),
            "accounts": results,
            "backlink_velocity": await self._evaluate_backlink_velocity_phase(),
        }

    async def _evaluate_backlink_velocity_phase(self) -> dict[str, Any]:
        """Graduate autonomous backlink velocity phase (week_1 -> week_2 -> week_3_plus)."""
        now = utcnow()
        async with self._uow_factory() as uow:
            phase = str(await uow.config.get_json("backlink_velocity_phase") or "week_1").strip().lower()
            started_raw = await uow.config.get_json("backlink_velocity_phase_started_at")
            if not started_raw:
                await uow.config.set_keys(
                    {
                        "backlink_velocity_phase": phase,
                        "backlink_velocity_phase_started_at": now.isoformat(),
                    },
                    actor_id="worker:warmup",
                )
                await uow.commit()
                return {"phase": phase, "graduated": False, "reason": "initialized"}
            try:
                started_dt = datetime.fromisoformat(str(started_raw))
            except ValueError:
                started_dt = now
            age_days = (now.replace(tzinfo=None) - started_dt.replace(tzinfo=None)).days
            next_phase = phase
            if phase == "week_1" and age_days >= 7:
                next_phase = "week_2"
            elif phase == "week_2" and age_days >= 14:
                next_phase = "week_3_plus"
            if next_phase != phase:
                await uow.config.set_keys(
                    {
                        "backlink_velocity_phase": next_phase,
                        "backlink_velocity_phase_started_at": now.isoformat(),
                    },
                    actor_id="worker:warmup",
                )
                await uow.commit()
                return {"phase": next_phase, "prev_phase": phase, "graduated": True}
        return {"phase": phase, "graduated": False, "age_days": age_days}

    async def dispatch_approved_if_ready(
        self,
        *,
        limit: int = 5,
        actor_id: str = "worker:outreach_dispatch",
        actor_scope: str = "worker",
        correlation_id: str = "outreach-send-dispatch",
    ) -> dict[str, Any]:
        """Safely dispatch approved email drafts only when accounts, warmup, quiet hours & drafts allow."""
        cfg = await self._config_service.get_runtime_config()
        if cfg.outbound_paused:
            return {"skipped": True, "reason": "outbound_paused", "queued": 0}

        if cfg.quiet_hours_enabled:
            hour = datetime.now(UTC).astimezone(ZoneInfo(self._settings.goal_timezone)).hour
            start_h = cfg.quiet_hours_start_hour
            end_h = cfg.quiet_hours_end_hour
            in_quiet = (
                (start_h <= hour < end_h)
                if start_h < end_h
                else (hour >= start_h or hour < end_h)
            )
            if in_quiet:
                return {"skipped": True, "reason": "quiet_hours_active", "queued": 0}

        async with self._uow_factory() as uow:
            active_accts = [
                a
                for a in await uow.workspaces.list_active_syncable()
                if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
            ]
            if not active_accts:
                return {"skipped": True, "reason": "no_active_outreach_account", "queued": 0}
            approved_drafts, _ = await uow.drafts.list_filtered(status="approved", limit=max(1, limit))
            if not approved_drafts:
                return {"skipped": True, "reason": "no_approved_drafts", "queued": 0}

        return await self.enqueue_approved_sends(
            account_label="auto",
            limit=limit,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )

    async def send_manual_email(
        self,
        *,
        account_id: int,
        to_email: str,
        subject: str,
        body_text: str,
        gmail_thread_id: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
        include_unsubscribe: bool = False,
        override_warmup: bool = False,
        idempotency_key: str | None = None,
        actor_id: str,
        actor_scopes: set[str] | None = None,
        correlation_id: str = "manual-send",
    ) -> dict[str, Any]:
        """Send a guarded 1-to-1 manual email or thread reply with double-click idempotency."""
        scopes = actor_scopes or set()
        if "admin:*" not in scopes and "outreach:approve" not in scopes:
            raise PolicyDeniedError(
                "OWNER_APPROVAL_REQUIRED",
                "Sending manual emails requires outreach:approve or admin:* scope",
                status_code=403,
            )

        clean_to = (_validate_clean_header(to_email, "To") or "").lower()
        if "@" not in clean_to or " " in clean_to:
            raise ValidationError("Invalid recipient email address")
        recipient_domain = clean_to.split("@", 1)[1]

        clean_subject = _validate_clean_header(subject, "Subject") or ""
        if not clean_subject:
            raise ValidationError("Subject must not be empty")
        if not body_text.strip():
            raise ValidationError("Email body must not be empty")
        clean_in_reply_to = _validate_clean_header(in_reply_to, "In-Reply-To")
        clean_references = _validate_clean_header(references, "References")
        clean_idem = (idempotency_key or "").strip() or None

        is_reply = bool(gmail_thread_id and gmail_thread_id.strip())
        clean_thread = gmail_thread_id.strip() if is_reply and gmail_thread_id else None
        if is_reply:
            clean_subject = _normalize_reply_subject(clean_subject)

        cfg = await self._config_service.get_runtime_config()
        if cfg.outbound_paused:
            raise PolicyDeniedError(
                "OUTBOUND_PAUSED", cfg.pause_reason or "Global outbound is paused"
            )

        now = utcnow()
        since_24h = now - timedelta(hours=24)
        since_7d = now - timedelta(days=7)

        # Pre-flight idempotency + account checks, then verify thread ownership outside TX
        async def _check_idempotency_and_account(
            uow: Any,
        ) -> tuple[Any | None, dict[str, Any] | None]:
            if clean_idem:
                existing_req = await uow.outreach.get_by_client_request_id(clean_idem)
                if existing_req is not None:
                    if existing_req["status"] in {"sent", "sending"}:
                        return None, existing_req
                    raise ConflictError(
                        f"Manual request '{clean_idem}' previously failed; retry with a new request ID"
                    )
            found = await uow.workspaces.get_by_id(account_id)
            if found is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            if found.account_role == AccountRole.WORKSPACE_OPS.value:
                raise PolicyDeniedError(
                    "ACCOUNT_ROLE_FORBIDDEN",
                    f"Workspace account '{found.label}' has role 'workspace_ops' and cannot send email",
                    status_code=403,
                )
            if found.status != AccountStatus.ACTIVE.value:
                raise PolicyDeniedError(
                    "WORKSPACE_ACCOUNT_INACTIVE",
                    f"Workspace account '{found.label}' status is '{found.status}'",
                    status_code=403,
                )
            return found, None

        async with self._uow_factory() as uow:
            _, cached_resp = await _check_idempotency_and_account(uow)
            if cached_resp is not None:
                return cached_resp

        if clean_thread:
            await self._gmail.gmail_verify_thread_exists(account_id, clean_thread)
        elif cfg.require_verified_to_send and self._email_verifier is not None:
            # Cold manual sends enforce email verification; inbound thread replies are exempt
            verif_res = await self._email_verifier.verify_email(
                clean_to, contact_source="manual", contact_confidence=1.0
            )
            verif_gate = GuardrailPolicyEngine._eval_email_verification(
                PolicyContext(
                    email_verification_status=verif_res.status,
                    contact_source="manual",
                    contact_confidence=1.0,
                    email_mx_provider=verif_res.mx_provider,
                    email_is_catch_all=verif_res.is_catch_all,
                    deliverability_score=verif_res.deliverability_score,
                ),
                cfg,
            )
            if not verif_gate.allowed:
                GUARDRAIL_DENIALS_TOTAL.labels(
                    action="manual.send", code="EMAIL_NOT_VERIFIED"
                ).inc()
                raise PolicyDeniedError(
                    "EMAIL_NOT_VERIFIED",
                    verif_gate.reason,
                    status_code=403,
                )

        # --- Phase 1: Guardrail Evaluation & DB Reservation ---
        async with self._uow_factory() as uow:
            acct, cached_resp = await _check_idempotency_and_account(uow)
            if cached_resp is not None:
                return cached_resp
            assert acct is not None

            sup = await uow.suppression.find_matching_values(clean_to)
            sup |= await uow.suppression.find_matching_values(recipient_domain)
            if sup:
                GUARDRAIL_DENIALS_TOTAL.labels(action="manual.send", code="SUPPRESSED_TARGET").inc()
                raise PolicyDeniedError(
                    "SUPPRESSED_TARGET",
                    f"Recipient '{clean_to}' matches active suppression entry ({sorted(sup)[0]})",
                    status_code=403,
                )

            sent_24h = await uow.outreach.count_sent_since(
                workspace_account_id=acct.id, since=since_24h
            )
            bounced_7d, total_7d = await uow.outreach.bounce_stats_since(acct.id, since_7d)
            bounce_pct = (bounced_7d / total_7d * 100.0) if total_7d > 0 else 0.0
            if bounce_pct >= cfg.bounce_rate_breaker_pct:
                await uow.config.set_keys(
                    {
                        "outbound_paused": True,
                        "pause_reason": f"Auto-paused: 7d bounce rate {bounce_pct:.2f}% >= {cfg.bounce_rate_breaker_pct:.2f}%",
                    },
                    actor_id="system:circuit_breaker",
                )
                raise PolicyDeniedError(
                    "BOUNCE_CIRCUIT_BREAKER",
                    f"Account 7d bounce rate {bounce_pct:.2f}% reached circuit breaker",
                    status_code=403,
                )

            hard_ceiling = 500 if acct.is_trial_account else 2000
            cap_limit = hard_ceiling if override_warmup else min(acct.daily_cap, hard_ceiling)
            if sent_24h >= cap_limit:
                raise PolicyDeniedError(
                    "WARMUP_CAP_EXCEEDED",
                    f"Rolling 24h cap reached ({sent_24h}/{cap_limit})",
                    status_code=403,
                )

            linked_prospect_id: int | None = None
            if clean_thread:
                corr_sent = await uow.outreach.find_for_reply_correlation(
                    gmail_thread_id=clean_thread,
                    candidate_message_ids=[],
                    from_email=None,
                )
                if corr_sent and corr_sent.get("prospect_id"):
                    linked_prospect_id = int(corr_sent["prospect_id"])
            if linked_prospect_id is None:
                matched_prospect = await uow.prospects.find_by_contact_email(clean_to)
                if matched_prospect:
                    linked_prospect_id = int(matched_prospect["id"])

            message_id = make_msgid(domain=acct.domain)
            unsub_token = secrets.token_urlsafe(24) if include_unsubscribe else None
            send_source = "reply" if clean_thread else "manual"

            td = await ensure_target_domain_in_uow(uow, recipient_domain)
            reserved = await uow.outreach.reserve_manual_send(
                target_domain_id=int(td["id"]) if td else None,
                workspace_account_id=acct.id,
                prospect_id=linked_prospect_id,
                send_source=send_source,
                client_request_id=clean_idem,
                sender_domain=acct.domain,
                from_email=acct.email_address,
                to_email=clean_to,
                recipient_domain=recipient_domain,
                subject=clean_subject,
                message_id=message_id,
                unsubscribe_token=unsub_token,
                thread_id=clean_thread or message_id,
            )
            email_id = int(reserved["id"])
            acct_from_name = acct.from_name
            acct_from_email = acct.email_address
            acct_domain = acct.domain

        # --- Phase 2: Network Dispatch outside DB transaction ---
        unsubscribe_url: str | None = None
        unsubscribe_email: str | None = None
        final_body = body_text.strip()
        if include_unsubscribe and unsub_token:
            unsubscribe_url = f"{self._settings.public_base_url.rstrip('/')}/u/{unsub_token}"
            unsubscribe_email = self._settings.unsubscribe_email or acct_from_email
            final_body = _render_body_with_unsubscribe(final_body, unsubscribe_url)

        try:
            send_result = await self._gmail.send_message(
                account_id=account_id,
                from_name=acct_from_name,
                from_email=acct_from_email,
                to_email=clean_to,
                subject=clean_subject,
                body_text=final_body,
                body_html=None,
                message_id=message_id,
                unsubscribe_url=unsubscribe_url,
                unsubscribe_email=unsubscribe_email,
                in_reply_to=clean_in_reply_to,
                references=clean_references or clean_in_reply_to,
                gmail_thread_id=clean_thread,
            )
        except (ExternalRateLimitError, WorkspaceAuthError, httpx.HTTPError) as exc:
            async with self._uow_factory() as uow:
                await uow.outreach.mark_failed(email_id, str(exc))
                EMAILS_SENT_TOTAL.labels(sender_domain=acct_domain, status="failed").inc()
            raise

        # --- Phase 3: Finalization, Auto-Reply Linking & Audit ---
        async with self._uow_factory() as uow:
            final_email = await uow.outreach.mark_sent(
                email_id,
                gmail_message_id=send_result["gmail_message_id"],
                gmail_thread_id=send_result["gmail_thread_id"],
            )
            replies_handled = 0
            if clean_thread:
                replies_handled = await uow.replies.mark_thread_handled_by_reply(
                    workspace_account_id=account_id,
                    gmail_thread_id=clean_thread,
                    actor_id=actor_id,
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="outreach:approve",
                action="manual_email.sent",
                entity_type="emails_sent",
                entity_id=email_id,
                after={
                    "send_source": send_source,
                    "to_email": clean_to,
                    "prospect_id": linked_prospect_id,
                    "gmail_message_id": send_result["gmail_message_id"],
                    "gmail_thread_id": send_result["gmail_thread_id"],
                    "replies_marked_handled": replies_handled,
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "manual_email.sent", "payload": final_email},
            )
            await uow.api_cache.delete_by_prefix(f"gmail_list:{account_id}:")
            EMAILS_SENT_TOTAL.labels(sender_domain=acct_domain, status="sent").inc()

        return dict(final_email or {})
