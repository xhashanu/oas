"""Null-safe Jinja2 draft generation, versioning, editing, and owner-gated approvals."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from jinja2 import Environment, StrictUndefined

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import AccountRole, DraftStatus, ProspectStatus
from oas.domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.observability import GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService

UNSUBSCRIBE_URL_PLACEHOLDER = "{{UNSUBSCRIBE_URL}}"

_JINJA_ENV = Environment(undefined=StrictUndefined, autoescape=False)

_STEP_TEMPLATES: dict[int, tuple[str, str]] = {
    1: (
        "{{ page_title }} — broken {{ anchor_label }} link",
        (
            "Hi {{ greeting_name }},\n\n"
            "I noticed on {{ section_clause }} ({{ target_url }}) that the link to "
            "{{ broken_url }} appears to be broken.\n\n"
            "{{ site_name }} maintains a free, fast replacement at {{ replacement_url }}.\n\n"
            "If it's helpful for your visitors, feel free to swap it in. No worries if not.\n\n"
            "— {{ owner_name }}\n"
            "{{ site_domain }}\n"
            "Unsubscribe instantly: {{ unsubscribe_url }}"
        ),
    ),
    2: (
        "Re: {{ page_title }} — broken {{ anchor_label }} link",
        (
            "Hi {{ greeting_name }},\n\n"
            "Quick follow-up in case my earlier note got buried — the link to {{ broken_url }} "
            "on {{ target_url }} was still returning an error, and {{ replacement_url }} "
            "is available as a direct replacement.\n\n"
            "— {{ owner_name }}\n"
            "{{ site_domain }}\n"
            "Unsubscribe instantly: {{ unsubscribe_url }}"
        ),
    ),
    3: (
        "Re: {{ page_title }} — broken {{ anchor_label }} link",
        (
            "Hi {{ greeting_name }},\n\n"
            "Last check-in so I don't clutter your inbox. Here is the replacement link if helpful "
            "later: {{ replacement_url }}.\n\n"
            "— {{ owner_name }}\n"
            "{{ site_domain }}\n"
            "Unsubscribe instantly: {{ unsubscribe_url }}"
        ),
    ),
}


def render_draft_template(
    prospect: dict[str, Any],
    *,
    step_number: int,
    settings: Settings,
) -> tuple[str, str]:
    """Render null-safe outreach subject & body using Jinja2 StrictUndefined."""
    subj_src, body_src = _STEP_TEMPLATES.get(step_number, _STEP_TEMPLATES[1])
    page_title = (
        str(prospect.get("page_section") or prospect.get("page_title") or "Your resource page")
        .split(">")[-1]
        .strip()
    )
    anchor = str(prospect.get("anchor_text") or "").strip()
    ctx = {
        "greeting_name": str(prospect.get("contact_name") or "there").strip(),
        "page_title": page_title or "Your resource page",
        "section_clause": (
            f"your {prospect['page_section']} section"
            if prospect.get("page_section")
            else "your resource page"
        ),
        "anchor_label": anchor or "resource",
        "target_url": str(prospect.get("target_url") or ""),
        "broken_url": str(prospect.get("broken_url") or "the external link"),
        "replacement_url": str(prospect.get("suggested_tool_url") or settings.site_base_url),
        "owner_name": settings.owner_name,
        "site_name": settings.site_name,
        "site_domain": settings.site_domain,
        "unsubscribe_url": UNSUBSCRIBE_URL_PLACEHOLDER,
    }
    subject = _JINJA_ENV.from_string(subj_src).render(**ctx)
    body = _JINJA_ENV.from_string(body_src).render(**ctx)
    return subject, body


class DraftService:
    """Manage draft generation, versioning, editing, and owner-only approvals."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        config_service: ConfigService,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service

    async def list_drafts(
        self,
        *,
        status: str | None = "pending",
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.drafts.list_filtered(
                status=status, active_only=active_only, limit=limit, offset=offset
            )

    async def create_draft(
        self,
        *,
        prospect_id: int,
        step_number: int = 1,
        sender_domain: str | None = None,
        custom_subject: str | None = None,
        custom_body: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        if step_number not in {1, 2, 3}:
            raise ValidationError("step_number must be 1, 2, or 3")

        cfg = await self._config_service.get_runtime_config()
        now = utcnow()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cooldown_since = now - timedelta(days=cfg.domain_cooldown_days)

        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
            if prospect is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")
            if not prospect.get("contact_email"):
                raise ValidationError(f"Prospect #{prospect_id} has no contact_email")

            email_norm = str(prospect["contact_email"]).strip().lower()
            domain = str(prospect["domain"]).strip().lower()
            sup = await uow.suppression.find_matching_values(email_norm)
            sup |= await uow.suppression.find_matching_values(domain)

            drafts_today = await uow.drafts.count_created_since(day_start)
            domain_outbound = await uow.outreach.count_domain_outbound_since(domain, cooldown_since)

            decision = GuardrailPolicyEngine.evaluate(
                "draft.create",
                PolicyContext(
                    actor_id=actor_id,
                    target_email=email_norm,
                    target_domain=domain,
                    suppressed_values=sup,
                    drafts_created_today=drafts_today,
                    domain_outbound_count_window=domain_outbound,
                ),
                cfg,
            )
            if not decision.allowed:
                GUARDRAIL_DENIALS_TOTAL.labels(action="draft.create", code=decision.code).inc()
                raise PolicyDeniedError(decision.code, decision.reason)

            resolved_sender_domain = sender_domain
            if not resolved_sender_domain:
                accounts = await uow.workspaces.list_active_syncable()
                outreach_accts = [
                    a
                    for a in accounts
                    if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                ]
                resolved_sender_domain = (
                    outreach_accts[0].domain if outreach_accts else self._settings.site_domain
                )

            if custom_subject and custom_body:
                subject = custom_subject.strip()
                body_text = custom_body.strip()
                if UNSUBSCRIBE_URL_PLACEHOLDER not in body_text:
                    body_text = f"{body_text}\n\nUnsubscribe instantly: {UNSUBSCRIBE_URL_PLACEHOLDER}"
            else:
                subject, body_text = render_draft_template(
                    prospect, step_number=step_number, settings=self._settings
                )

            body_hash = hashlib.sha256(body_text.encode("utf-8")).hexdigest()
            draft = await uow.drafts.create_versioned(
                prospect_id=prospect_id,
                step_number=step_number,
                sender_domain=resolved_sender_domain,
                subject=subject,
                body_text=body_text,
                body_html=None,
                body_hash=body_hash,
                created_by=actor_id,
            )
            if prospect["status"] in {
                ProspectStatus.DISCOVERED.value,
                ProspectStatus.NEEDS_REVIEW.value,
                ProspectStatus.QUALIFIED.value,
            }:
                await uow.prospects.update_fields(prospect_id, status=ProspectStatus.DRAFTED.value)

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="draft.created",
                entity_type="draft",
                entity_id=draft["id"],
                after=draft,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": draft})
            await uow.outbox.emit(
                "telegram.alert",
                {
                    "severity": "info",
                    "title": f"New Draft #{draft['id']} ({domain})",
                    "details": f"To: {email_norm}\nSubject: {subject}",
                    "inline_buttons": [
                        [
                            {"text": "✅ Approve", "callback_data": f"approve:{draft['id']}"},
                            {"text": "❌ Reject", "callback_data": f"reject:{draft['id']}"},
                        ]
                    ],
                },
            )
        return draft

    async def edit_draft(
        self,
        draft_id: int,
        *,
        subject: str | None = None,
        body_text: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            before = await uow.drafts.get_by_id(draft_id)
            if before is None:
                raise NotFoundError(f"Draft #{draft_id} not found")
            new_body = body_text
            if new_body is not None and UNSUBSCRIBE_URL_PLACEHOLDER not in new_body and "/u/" not in new_body:
                new_body = f"{new_body.strip()}\n\nUnsubscribe instantly: {UNSUBSCRIBE_URL_PLACEHOLDER}"
            body_hash = hashlib.sha256(new_body.encode("utf-8")).hexdigest() if new_body else None
            after = await uow.drafts.update_content(
                draft_id, subject=subject, body_text=new_body, body_hash=body_hash
            )
            if after is None:
                raise ConflictError(f"Draft #{draft_id} cannot be edited in status '{before['status']}'")
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="draft.edited",
                entity_type="draft",
                entity_id=draft_id,
                before=before,
                after=after,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": after})
        return after

    async def approve_draft(
        self,
        draft_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        cfg = await self._config_service.get_runtime_config()
        cooldown_since = utcnow() - timedelta(days=cfg.domain_cooldown_days)

        async with self._uow_factory() as uow:
            draft = await uow.drafts.get_by_id(draft_id)
            if draft is None:
                raise NotFoundError(f"Draft #{draft_id} not found")
            email_norm = str(draft.get("contact_email") or "").strip().lower()
            domain = str(draft.get("prospect_domain") or "").strip().lower()
            sup = await uow.suppression.find_matching_values(email_norm)
            sup |= await uow.suppression.find_matching_values(domain)
            domain_outbound = await uow.outreach.count_domain_outbound_since(domain, cooldown_since)

            decision = GuardrailPolicyEngine.evaluate(
                "draft.approve",
                PolicyContext(
                    actor_id=actor_id,
                    actor_scopes=actor_scopes,
                    target_email=email_norm,
                    target_domain=domain,
                    suppressed_values=sup,
                    domain_outbound_count_window=domain_outbound,
                    draft_status=DraftStatus(draft["status"]),
                ),
                cfg,
            )
            if not decision.allowed:
                GUARDRAIL_DENIALS_TOTAL.labels(action="draft.approve", code=decision.code).inc()
                raise PolicyDeniedError(decision.code, decision.reason, status_code=403)

            updated = await uow.drafts.transition_status(
                draft_id,
                expected_status=DraftStatus.PENDING.value,
                new_status=DraftStatus.APPROVED.value,
                approved_by=actor_id,
                approved_at=utcnow(),
            )
            if updated is None:
                raise ConflictError(f"Draft #{draft_id} could not be approved concurrently")

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="draft.approved",
                entity_type="draft",
                entity_id=draft_id,
                before={"status": draft["status"]},
                after={"status": updated["status"], "approved_by": actor_id},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": updated})
        return updated

    async def reject_draft(
        self,
        draft_id: int,
        *,
        reason: str,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            draft = await uow.drafts.get_by_id(draft_id)
            if draft is None:
                raise NotFoundError(f"Draft #{draft_id} not found")
            updated = await uow.drafts.transition_status(
                draft_id,
                expected_status=str(draft["status"]),
                new_status=DraftStatus.REJECTED.value,
                rejection_reason=reason.strip(),
            )
            if updated is None:
                raise ConflictError(f"Draft #{draft_id} state changed concurrently")
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="draft.rejected",
                entity_type="draft",
                entity_id=draft_id,
                before={"status": draft["status"]},
                after={"status": "rejected", "reason": reason},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": updated})
        return updated

    async def prepare_followup_candidates(self, *, limit: int = 25) -> list[dict[str, Any]]:
        cfg = await self._config_service.get_runtime_config()
        async with self._uow_factory() as uow:
            return await uow.outreach.list_followup_candidates(
                wait_days=cfg.followup_wait_days, limit=limit
            )
