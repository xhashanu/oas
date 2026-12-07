"""Idempotent outreach send pipeline, staggered pacing, warmup tracking, and bounce breaker."""

from __future__ import annotations

import json
import random
import secrets
from datetime import timedelta
from email.utils import make_msgid
from typing import Any

import httpx

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    WARMUP_CAPS,
    AccountRole,
    AccountStatus,
    DraftStatus,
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
    ValidationError,
    WorkspaceAuthError,
)
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.infra.gmail_client import WorkspaceApiClient
from oas.observability import EMAILS_SENT_TOTAL, GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService
from oas.services.draft_service import UNSUBSCRIBE_URL_PLACEHOLDER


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
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service
        self._gmail = gmail_client

    async def enqueue_approved_sends(
        self,
        *,
        account_label: str,
        limit: int = 5,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
        idempotency_prefix: str | None = None,
    ) -> dict[str, Any]:
        """Transition approved drafts -> queued_send and stagger send_email jobs (90-180s)."""
        cfg = await self._config_service.get_runtime_config()
        if cfg.outbound_paused:
            raise PolicyDeniedError(
                "OUTBOUND_PAUSED", cfg.pause_reason or "Global outbound is paused"
            )

        now = utcnow()
        since_24h = now - timedelta(hours=24)
        since_7d = now - timedelta(days=7)

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_label(account_label.strip())
            if acct is None:
                raise NotFoundError(f"Workspace account '{account_label}' not found")
            if acct.account_role == AccountRole.WORKSPACE_OPS.value:
                raise PolicyDeniedError(
                    "ACCOUNT_ROLE_FORBIDDEN",
                    f"Workspace account '{account_label}' has role 'workspace_ops' and cannot send outreach",
                )
            if acct.status != AccountStatus.ACTIVE.value:
                raise PolicyDeniedError(
                    "WORKSPACE_ACCOUNT_INACTIVE",
                    f"Workspace account '{account_label}' status is '{acct.status}'",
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
                    f"Bounce rate {bounce_pct:.2f}% tripped breaker",
                )

            hard_ceiling = 500 if acct.is_trial_account else 2000
            effective_cap = min(acct.daily_cap, hard_ceiling)
            remaining = max(0, effective_cap - sent_24h)
            batch_limit = min(limit, remaining)
            if batch_limit <= 0:
                return {"enqueued": 0, "job_ids": [], "reason": "Rolling 24h cap reached"}

            candidates = await uow.drafts.list_approved_for_domain(acct.domain, limit=batch_limit)
            if len(candidates) < batch_limit and acct.domain != self._settings.site_domain:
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
            latest_sched = await uow.jobs.get_latest_scheduled_at("send_email")
            cursor_time = max(now, latest_sched) if latest_sched else now

            job_ids: list[int] = []
            draft_ids: list[int] = []
            for idx, draft in enumerate(candidates):
                # Re-verify suppression before queuing
                prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
                if prospect is None or not prospect.get("contact_email"):
                    continue
                email_norm = str(prospect["contact_email"]).strip().lower()
                sup = await uow.suppression.find_matching_values(email_norm)
                sup |= await uow.suppression.find_matching_values(str(prospect["domain"]))
                if sup:
                    continue

                transitioned = await uow.drafts.transition_status(
                    int(draft["id"]),
                    expected_status=DraftStatus.APPROVED.value,
                    new_status=DraftStatus.QUEUED_SEND.value,
                )
                if transitioned is None:
                    continue

                if idx > 0 or latest_sched is not None:
                    jitter = random.randint(cfg.min_send_gap_seconds, cfg.max_send_gap_seconds)
                    cursor_time = cursor_time + timedelta(seconds=jitter)

                idem_key = (
                    f"{idempotency_prefix}:draft:{draft['id']}"
                    if idempotency_prefix
                    else None
                )
                job, _created = await uow.jobs.enqueue(
                    job_type="send_email",
                    payload_json=json.dumps(
                        {"draft_id": draft["id"], "account_id": acct.id}
                    ),
                    priority=70,
                    scheduled_at=cursor_time,
                    max_attempts=3,
                    idempotency_key=idem_key,
                )
                job_ids.append(int(job["id"]))
                draft_ids.append(int(draft["id"]))

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="outreach.batch_queued",
                entity_type="workspace_account",
                entity_id=acct.id,
                after={"job_ids": job_ids, "draft_ids": draft_ids},
            )

        return {"enqueued": len(job_ids), "job_ids": job_ids, "draft_ids": draft_ids}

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

        # --- Phase 1: Atomic DB Reservation + Guardrail Check ---
        async with self._uow_factory() as uow:
            draft = await uow.drafts.get_by_id(draft_id)
            if draft is None:
                raise NotFoundError(f"Draft #{draft_id} not found")
            prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
            if prospect is None or not prospect.get("contact_email"):
                raise ConflictError(f"Draft #{draft_id} prospect missing contact_email")

            acct = None
            if account_id is not None:
                acct = await uow.workspaces.get_by_id(account_id)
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

            reserved = await uow.outreach.reserve_send(
                draft_id=draft_id,
                prospect_id=int(draft["prospect_id"]),
                workspace_account_id=acct.id,
                step_number=int(draft["step_number"]),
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
            EMAILS_SENT_TOTAL.labels(sender_domain=acct.domain, status="sent").inc()
        return dict(final_email or {})

    async def evaluate_warmup_graduation(self, account_id: int) -> dict[str, Any]:
        """Evaluate rolling 7d bounce (< 2.0%) and >= 7 active days for warmup advancement."""
        since_7d = utcnow() - timedelta(days=7)
        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            active_days = await uow.outreach.count_active_sending_days(account_id)
            bounced, total = await uow.outreach.bounce_stats_since(account_id, since_7d)
            bounce_pct = (bounced / total * 100.0) if total > 0 else 0.0

            current_phase = WarmupPhase(acct.warmup_phase)
            next_phase: WarmupPhase | None = None
            if current_phase == WarmupPhase.WEEK_1 and active_days >= 7 and bounce_pct < 2.0:
                next_phase = WarmupPhase.WEEK_2
            elif current_phase == WarmupPhase.WEEK_2 and active_days >= 14 and bounce_pct < 2.0:
                next_phase = WarmupPhase.WEEK_3_PLUS

            if next_phase is not None:
                new_cap = WARMUP_CAPS[next_phase]
                await uow.workspaces.update_fields(
                    account_id, warmup_phase=next_phase.value, daily_cap=new_cap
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
                return {
                    "graduated": True,
                    "phase": next_phase.value,
                    "daily_cap": new_cap,
                    "active_days": active_days,
                    "bounce_rate_7d_pct": round(bounce_pct, 2),
                }

        return {
            "graduated": False,
            "phase": current_phase.value,
            "daily_cap": acct.daily_cap,
            "active_days": active_days,
            "bounce_rate_7d_pct": round(bounce_pct, 2),
        }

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

            reserved = await uow.outreach.reserve_manual_send(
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
            EMAILS_SENT_TOTAL.labels(sender_domain=acct_domain, status="sent").inc()

        return dict(final_email or {})
