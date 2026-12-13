"""Null-safe Jinja2 draft generation, versioning, editing, and owner-gated approvals."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, StrictUndefined

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.draft_linter import lint_draft_content
from oas.domain.enums import (
    AccountRole,
    AutonomyTier,
    DraftStatus,
    EmailVerificationStatus,
    ProspectStatus,
)
from oas.domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.infra.http_safe import SafeHttpClient
from oas.observability import GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService

if TYPE_CHECKING:
    from oas.infra.llm_gateway import LlmGateway
    from oas.services.memory_rag_service import MemoryRagService
    from oas.services.shared_context_service import SharedContextService

UNSUBSCRIBE_URL_PLACEHOLDER = "{{UNSUBSCRIBE_URL}}"

_JINJA_ENV = Environment(undefined=StrictUndefined, autoescape=False)

_TEMPLATE_VARIANTS: dict[str, dict[int, tuple[str, str]]] = {
    "default": {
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
    },
    "value_first": {
        1: (
            "Free {{ anchor_label }} replacement for {{ page_title }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "{{ site_name }} hosts a zero-ad, instant {{ anchor_label }} tool at {{ replacement_url }} "
                "that pairs well with {{ section_clause }} ({{ target_url }}).\n\n"
                "I reached out because the existing link to {{ broken_url }} currently returns an error "
                "for visitors. Hope this saves you a quick fix!\n\n"
                "— {{ owner_name }}\n"
                "{{ site_domain }}\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
        2: (
            "Re: Free {{ anchor_label }} replacement for {{ page_title }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "Bumping this briefly — {{ replacement_url }} stays maintained and fast with no sign-up wall "
                "if you'd like to swap out {{ broken_url }} on {{ target_url }}.\n\n"
                "— {{ owner_name }}\n"
                "{{ site_domain }}\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
        3: (
            "Re: Free {{ anchor_label }} replacement for {{ page_title }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "Closing the loop on {{ target_url }} — feel free to bookmark {{ replacement_url }} "
                "whenever you next update {{ section_clause }}.\n\n"
                "— {{ owner_name }}\n"
                "{{ site_domain }}\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
    },
    "concise_nudge": {
        1: (
            "Quick fix for {{ target_url }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "Spotted a dead link ({{ broken_url }}) under {{ section_clause }} on {{ target_url }}. "
                "You can point it to {{ replacement_url }} if you'd like a live replacement.\n\n"
                "— {{ owner_name }} ({{ site_domain }})\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
        2: (
            "Re: Quick fix for {{ target_url }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "Just checking in on that broken link ({{ broken_url }}) on {{ target_url }} — "
                "{{ replacement_url }} is ready whenever you update the page.\n\n"
                "— {{ owner_name }} ({{ site_domain }})\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
        3: (
            "Re: Quick fix for {{ target_url }}",
            (
                "Hi {{ greeting_name }},\n\n"
                "Final note — {{ replacement_url }} is available anytime if you decide to replace {{ broken_url }}.\n\n"
                "— {{ owner_name }} ({{ site_domain }})\n"
                "Unsubscribe instantly: {{ unsubscribe_url }}"
            ),
        ),
    },
}

_STEP_TEMPLATES = _TEMPLATE_VARIANTS["default"]

_NON_BROKEN_STEP1_TEMPLATES: dict[str, tuple[str, str]] = {
    "brand_mention": (
        "Thanks for mentioning {{ site_name }} on {{ page_title }}",
        (
            "Hi {{ greeting_name }},\n\n"
            "Thanks for referencing {{ site_name }} on {{ section_clause }} ({{ target_url }})!\n\n"
            "If you'd like to make it clickable for readers, {{ replacement_url }} is the direct canonical URL.\n\n"
            "— {{ owner_name }}\n"
            "{{ site_domain }}\n"
            "Unsubscribe instantly: {{ unsubscribe_url }}"
        ),
    ),
    "topic_match": (
        "Resource suggestion for {{ page_title }}",
        (
            "Hi {{ greeting_name }},\n\n"
            "I was reading {{ section_clause }} on {{ target_url }} and thought your visitors might find "
            "{{ site_name }}'s free tool at {{ replacement_url }} useful alongside your existing links.\n\n"
            "No pressure at all — just wanted to share it in case it helps!\n\n"
            "— {{ owner_name }}\n"
            "{{ site_domain }}\n"
            "Unsubscribe instantly: {{ unsubscribe_url }}"
        ),
    ),
}


def available_template_variants() -> list[str]:
    return sorted(_TEMPLATE_VARIANTS.keys())


def resolve_template_variant(
    requested: str | None,
    *,
    default_variant: str = "default",
    prospect_id: int,
    step_number: int,
    is_custom: bool = False,
) -> str:
    if is_custom and not requested:
        return "custom"
    chosen = (requested or default_variant or "default").strip().lower()
    if chosen == "auto":
        variants = available_template_variants()
        return variants[(prospect_id + step_number) % len(variants)]
    if chosen == "custom" and is_custom:
        return "custom"
    if chosen not in _TEMPLATE_VARIANTS:
        raise ValidationError(
            f"Unknown template_variant '{chosen}'. Expected one of: {', '.join([*available_template_variants(), 'auto'])}"
        )
    return chosen


def render_draft_template(
    prospect: dict[str, Any],
    *,
    step_number: int,
    settings: Settings,
    template_variant: str = "default",
) -> tuple[str, str]:
    """Render null-safe outreach subject & body using Jinja2 StrictUndefined."""
    variant_map = _TEMPLATE_VARIANTS.get(template_variant)
    if variant_map is None:
        raise ValidationError(f"Unknown template_variant '{template_variant}'")

    discovery_mode = str(prospect.get("discovery_mode") or "broken_link").strip().lower()
    if (
        step_number == 1
        and not prospect.get("broken_url")
        and discovery_mode in _NON_BROKEN_STEP1_TEMPLATES
        and template_variant == "default"
    ):
        subj_src, body_src = _NON_BROKEN_STEP1_TEMPLATES[discovery_mode]
    else:
        subj_src, body_src = variant_map.get(step_number, variant_map[1])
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
        http_client: SafeHttpClient | None = None,
        llm_gateway: LlmGateway | None = None,
        shared_context: SharedContextService | None = None,
        memory_rag: MemoryRagService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service
        self._http = http_client
        self._llm = llm_gateway
        self._shared_context = shared_context
        self._memory_rag = memory_rag

    @staticmethod
    def _parse_verif_status(raw: Any) -> EmailVerificationStatus:
        try:
            return EmailVerificationStatus(str(raw or "guess"))
        except ValueError:
            return EmailVerificationStatus.GUESS

    @staticmethod
    def _format_warnings_summary(warnings: list[dict[str, Any]]) -> str:
        if not warnings:
            return ""
        lines = [
            f"- [{str(w.get('severity') or 'warning').upper()}] {w.get('code')}: {w.get('message')}"
            for w in warnings[:4]
        ]
        if len(warnings) > 4:
            lines.append(f"- ...and {len(warnings) - 4} more warning(s)")
        return "\n\nQuality checks:\n" + "\n".join(lines)

    async def _check_replacement_link(
        self, url: str | None
    ) -> tuple[bool | None, int | None, str | None]:
        clean_target = (url or "").strip()
        if not clean_target or self._http is None:
            return None, None, None

        cache_key = (
            "link_preflight:"
            + hashlib.sha256(clean_target.encode("utf-8")).hexdigest()[:32]
        )
        async with self._uow_factory() as uow:
            cached = await uow.api_cache.get(cache_key)
        if isinstance(cached, dict):
            return (
                cached.get("reachable"),
                int(cached["status_code"]) if cached.get("status_code") is not None else None,
                str(cached["detail"]) if cached.get("detail") is not None else None,
            )

        reachable: bool | None = None
        status_code: int | None = None
        detail: str | None = None
        try:
            resp = await self._http.head(clean_target, timeout=8.0)
            if resp.status_code in {403, 405, 501}:
                resp = await self._http.get(clean_target, timeout=8.0, max_read_bytes=32_768)
            status_code = int(resp.status_code)
            reachable = 200 <= status_code < 400
            if not reachable:
                detail = f"HTTP {status_code}"
        except Exception as exc:
            reachable = False
            detail = str(exc)[:180]

        async with self._uow_factory() as uow:
            await uow.api_cache.set(
                cache_key,
                namespace="link_preflight",
                payload={
                    "url": clean_target,
                    "reachable": reachable,
                    "status_code": status_code,
                    "detail": detail,
                },
                ttl_seconds=3600,
            )
        return reachable, status_code, detail

    async def lint_draft_payload(
        self,
        *,
        subject: str,
        body_text: str,
        suggested_tool_url: str | None = None,
    ) -> dict[str, Any]:
        """Run pre-flight content & replacement-link lint on draft text."""
        reachable, status_code, detail = await self._check_replacement_link(suggested_tool_url)
        return lint_draft_content(
            subject=subject,
            body_text=body_text,
            suggested_tool_url=suggested_tool_url,
            link_reachable=reachable,
            link_status_code=status_code,
            link_detail=detail,
        )

    async def run_draft_lint(
        self,
        draft_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Re-run pre-flight lint checks on an existing draft and persist warnings."""
        async with self._uow_factory() as uow:
            draft = await uow.drafts.get_by_id(draft_id)
            if draft is None:
                raise NotFoundError(f"Draft #{draft_id} not found")

        lint_res = await self.lint_draft_payload(
            subject=str(draft["subject"]),
            body_text=str(draft["body_text"]),
            suggested_tool_url=draft.get("suggested_tool_url"),
        )
        warnings_json = json.dumps(lint_res["warnings"])
        checked_at = utcnow()

        async with self._uow_factory() as uow:
            updated = await uow.drafts.update_content(
                draft_id,
                quality_warnings_json=warnings_json,
                quality_checked_at=checked_at,
            )
            if updated is None:
                updated = {
                    **draft,
                    "quality_warnings_json": warnings_json,
                    "quality_warnings": lint_res["warnings"],
                    "quality_checked_at": checked_at,
                }
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="draft.linted",
                entity_type="draft",
                entity_id=draft_id,
                after={
                    "blocking_errors": lint_res["blocking_errors"],
                    "warning_count": len(lint_res["warnings"]),
                },
            )
            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": updated})
        return {**updated, "lint": lint_res}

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
        template_variant: str | None = None,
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
            domain_outbound = await uow.outreach.count_domain_outbound_since(
                domain,
                cooldown_since,
                exclude_email=email_norm if step_number > 1 else None,
            )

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
            prior_human_approved = await uow.drafts.has_human_approved_prior_step(
                prospect_id, before_step=step_number
            )

        is_custom = bool(custom_subject and custom_body)
        resolved_variant = resolve_template_variant(
            template_variant,
            default_variant=cfg.default_template_variant,
            prospect_id=prospect_id,
            step_number=step_number,
            is_custom=is_custom,
        )

        if is_custom:
            assert custom_subject is not None and custom_body is not None
            subject = custom_subject.strip()
            body_text = custom_body.strip()
            if UNSUBSCRIBE_URL_PLACEHOLDER not in body_text:
                body_text = f"{body_text}\n\nUnsubscribe instantly: {UNSUBSCRIBE_URL_PLACEHOLDER}"
        else:
            subject, body_text = await self._generate_quill_or_template(
                prospect=prospect,
                step_number=step_number,
                resolved_variant=resolved_variant,
            )

        lint_res = await self.lint_draft_payload(
            subject=subject,
            body_text=body_text,
            suggested_tool_url=prospect.get("suggested_tool_url"),
        )
        warnings_list: list[dict[str, Any]] = list(lint_res["warnings"])
        blocking_errors = int(lint_res["blocking_errors"])
        warnings_json = json.dumps(warnings_list)
        checked_at = utcnow()
        body_hash = hashlib.sha256(body_text.encode("utf-8")).hexdigest()

        async with self._uow_factory() as uow:
            draft = await uow.drafts.create_versioned(
                prospect_id=prospect_id,
                step_number=step_number,
                sender_domain=resolved_sender_domain,
                template_variant=resolved_variant,
                subject=subject,
                body_text=body_text,
                body_html=None,
                body_hash=body_hash,
                created_by=actor_id,
                quality_warnings_json=warnings_json,
                quality_checked_at=checked_at,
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

            auto_approved = False
            if (
                cfg.autonomy_tier != AutonomyTier.TIER1
                and cfg.auto_approve_verified_followups
                and step_number in {2, 3}
            ):
                verif_status = self._parse_verif_status(prospect.get("email_verification_status"))
                auto_decision = GuardrailPolicyEngine.evaluate(
                    "draft.approve",
                    PolicyContext(
                        actor_id=actor_id,
                        actor_scopes=set(),
                        target_email=email_norm,
                        target_domain=domain,
                        suppressed_values=sup,
                        domain_outbound_count_window=domain_outbound,
                        draft_status=DraftStatus.PENDING,
                        draft_step_number=step_number,
                        prior_step_human_approved=prior_human_approved,
                        quality_blocking_errors=blocking_errors,
                        email_verification_status=verif_status,
                        email_verified_at=prospect.get("email_verified_at"),
                        contact_source=str(prospect.get("contact_source") or "unknown"),
                        contact_confidence=float(prospect.get("contact_confidence") or 0.0),
                        email_mx_provider=prospect.get("email_mx_provider"),
                        email_is_catch_all=prospect.get("email_is_catch_all"),
                        deliverability_score=float(prospect.get("deliverability_score") or 0.0),
                    ),
                    cfg,
                )
                if auto_decision.allowed and auto_decision.details.get("auto_approved"):
                    auto_actor = f"auto:{cfg.autonomy_tier.value}:verified_followup"
                    approved_draft = await uow.drafts.transition_status(
                        int(draft["id"]),
                        expected_status=DraftStatus.PENDING.value,
                        new_status=DraftStatus.APPROVED.value,
                        approved_by=auto_actor,
                        approved_at=utcnow(),
                    )
                    if approved_draft is not None:
                        draft = approved_draft
                        auto_approved = True
                        await uow.audit.record(
                            correlation_id=correlation_id,
                            actor_id=auto_actor,
                            actor_scope="policy:auto",
                            action="draft.auto_approved",
                            entity_type="draft",
                            entity_id=draft["id"],
                            before={"status": DraftStatus.PENDING.value},
                            after={
                                "status": draft["status"],
                                "approved_by": auto_actor,
                                "policy": auto_decision.details.get("policy"),
                            },
                        )

            await uow.outbox.emit("ws.broadcast", {"type": "draft.updated", "payload": draft})
            warnings_suffix = self._format_warnings_summary(warnings_list)
            if auto_approved:
                await uow.outbox.emit(
                    "telegram.alert",
                    {
                        "severity": "info",
                        "title": f"Auto-Approved Follow-up Draft #{draft['id']} ({domain})",
                        "details": (
                            f"To: {email_norm} (step {step_number}, {cfg.autonomy_tier.value})\n"
                            f"Subject: {subject}{warnings_suffix}"
                        ),
                    },
                )
            else:
                await uow.outbox.emit(
                    "telegram.alert",
                    {
                        "severity": "warning" if blocking_errors > 0 else "info",
                        "title": f"New Draft #{draft['id']} ({domain})",
                        "details": f"To: {email_norm}\nSubject: {subject}{warnings_suffix}",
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
        effective_subject = subject if subject is not None else str(before["subject"])
        effective_body = new_body if new_body is not None else str(before["body_text"])
        lint_res = await self.lint_draft_payload(
            subject=effective_subject,
            body_text=effective_body,
            suggested_tool_url=before.get("suggested_tool_url"),
        )
        body_hash = hashlib.sha256(new_body.encode("utf-8")).hexdigest() if new_body else None

        async with self._uow_factory() as uow:
            after = await uow.drafts.update_content(
                draft_id,
                subject=subject,
                body_text=new_body,
                body_hash=body_hash,
                quality_warnings_json=json.dumps(lint_res["warnings"]),
                quality_checked_at=utcnow(),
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
            step_num = int(draft["step_number"])
            domain_outbound = await uow.outreach.count_domain_outbound_since(
                domain,
                cooldown_since,
                exclude_email=email_norm if step_num > 1 else None,
            )
            prior_human_approved = await uow.drafts.has_human_approved_prior_step(
                int(draft["prospect_id"]), before_step=step_num
            )
            warnings = draft.get("quality_warnings") or []
            blocking_errors = sum(
                1 for w in warnings if isinstance(w, dict) and w.get("severity") == "error"
            )
            verif_status = self._parse_verif_status(draft.get("email_verification_status"))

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
                    draft_step_number=step_num,
                    prior_step_human_approved=prior_human_approved,
                    quality_blocking_errors=blocking_errors,
                    email_verification_status=verif_status,
                    email_verified_at=draft.get("email_verified_at"),
                    contact_source=str(draft.get("contact_source") or "unknown"),
                    contact_confidence=float(draft.get("contact_confidence") or 0.0),
                    email_mx_provider=draft.get("email_mx_provider"),
                    email_is_catch_all=draft.get("email_is_catch_all"),
                    deliverability_score=float(draft.get("deliverability_score") or 0.0),
                    email_verifier_api_configured=bool(
                        self._settings.reoon_api_key
                        or self._settings.zerobounce_api_key
                        or self._settings.emailverify_api_key
                    ),
                ),
                cfg,
            )
            if not decision.allowed:
                GUARDRAIL_DENIALS_TOTAL.labels(action="draft.approve", code=decision.code).inc()
                raise PolicyDeniedError(decision.code, decision.reason, status_code=403)

            auto_approved = bool(decision.details.get("auto_approved"))
            approved_by_val = (
                f"auto:{cfg.autonomy_tier.value}:verified_followup" if auto_approved else actor_id
            )
            updated = await uow.drafts.transition_status(
                draft_id,
                expected_status=DraftStatus.PENDING.value,
                new_status=DraftStatus.APPROVED.value,
                approved_by=approved_by_val,
                approved_at=utcnow(),
            )
            if updated is None:
                raise ConflictError(f"Draft #{draft_id} could not be approved concurrently")

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=approved_by_val,
                actor_scope="policy:auto" if auto_approved else ",".join(sorted(actor_scopes)),
                action="draft.auto_approved" if auto_approved else "draft.approved",
                entity_type="draft",
                entity_id=draft_id,
                before={"status": draft["status"]},
                after={"status": updated["status"], "approved_by": approved_by_val},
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

    async def run_followup_draft_batch(
        self,
        *,
        limit: int = 25,
        template_variant: str = "auto",
        actor_id: str = "worker:followup",
        actor_scope: str = "worker",
        correlation_id: str = "followup-batch",
    ) -> dict[str, Any]:
        """Automatically draft eligible Step 2/3 follow-ups within daily_draft_cap."""
        cfg = await self._config_service.get_runtime_config()
        now = utcnow()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        async with self._uow_factory() as uow:
            drafts_today = await uow.drafts.count_created_since(day_start)
            remaining_cap = max(0, cfg.daily_draft_cap - drafts_today)
            if remaining_cap <= 0:
                return {
                    "candidates_checked": 0,
                    "drafts_created": 0,
                    "draft_ids": [],
                    "skipped_suppressed": 0,
                    "skipped_cap": 1,
                    "by_step": {"2": 0, "3": 0},
                    "by_variant": {},
                    "reason": f"Daily draft cap ({cfg.daily_draft_cap}) reached",
                }
            candidates = await uow.outreach.list_followup_candidates(
                wait_days=cfg.followup_wait_days,
                limit=min(limit, remaining_cap),
            )

        draft_ids: list[int] = []
        skipped_suppressed = 0
        skipped_errors = 0
        by_step = {"2": 0, "3": 0}
        by_variant: dict[str, int] = {}

        for cand in candidates:
            pid = int(cand["prospect_id"])
            next_step = int(cand["next_step"])
            try:
                created = await self.create_draft(
                    prospect_id=pid,
                    step_number=next_step,
                    sender_domain=str(cand.get("sender_domain") or self._settings.site_domain),
                    template_variant=template_variant,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
            except PolicyDeniedError as exc:
                if exc.code == "SUPPRESSED_TARGET":
                    skipped_suppressed += 1
                    continue
                if exc.code == "DAILY_DRAFT_CAP_REACHED":
                    break
                skipped_errors += 1
                continue
            draft_ids.append(int(created["id"]))
            step_key = str(next_step)
            by_step[step_key] = by_step.get(step_key, 0) + 1
            var_key = str(created.get("template_variant") or "default")
            by_variant[var_key] = by_variant.get(var_key, 0) + 1

        return {
            "candidates_checked": len(candidates),
            "drafts_created": len(draft_ids),
            "draft_ids": draft_ids,
            "skipped_suppressed": skipped_suppressed,
            "skipped_errors": skipped_errors,
            "by_step": by_step,
            "by_variant": by_variant,
        }

    @staticmethod
    def _has_unresolved_placeholders(text: str) -> bool:
        stripped = text.replace(UNSUBSCRIBE_URL_PLACEHOLDER, "")
        return bool(
            "{{" in stripped
            or "}}" in stripped
            or "[INSERT" in stripped.upper()
            or "[YOUR" in stripped.upper()
        )

    async def _generate_quill_or_template(
        self,
        *,
        prospect: dict[str, Any],
        step_number: int,
        resolved_variant: str,
    ) -> tuple[str, str]:
        if self._llm is None or not self._llm.configured:
            return render_draft_template(
                prospect,
                step_number=step_number,
                settings=self._settings,
                template_variant=resolved_variant,
            )

        domain = str(prospect.get("domain") or "")
        ctx_block = (
            await self._shared_context.build_context_window(for_agent_slug="quill", token_budget=600)
            if self._shared_context is not None
            else ""
        )
        rag_block = (
            await self._memory_rag.format_memory_block(
                query=f"{domain} {prospect.get('page_title') or ''} {prospect.get('discovery_mode') or ''}",
                agent_slug="quill",
                domain=domain or None,
                max_tokens=300,
            )
            if self._memory_rag is not None
            else ""
        )

        static_sys = (
            "You are Quill, OAS's Outreach Copywriter. Write a complete, natural, concise outreach email "
            "(<= 150 words) with zero unresolved {{placeholders}} or [brackets]. "
            'Respond strictly as JSON: {"subject": "...", "body_text": "..."}'
        )
        prospect_ctx = {
            "domain": domain,
            "target_url": prospect.get("target_url"),
            "page_title": prospect.get("page_title"),
            "section_heading": prospect.get("section_heading"),
            "broken_url": prospect.get("broken_url"),
            "suggested_tool_url": prospect.get("suggested_tool_url"),
            "discovery_mode": prospect.get("discovery_mode"),
            "step_number": step_number,
            "site_name": self._settings.site_name,
            "site_domain": self._settings.site_domain,
            "owner_name": self._settings.owner_name,
        }
        dynamic_usr = (
            f"PROSPECT CONTEXT:\n{json.dumps(prospect_ctx, ensure_ascii=False)}\n"
            + (f"\n{ctx_block}\n" if ctx_block else "")
            + (f"\n{rag_block}\n" if rag_block else "")
        )

        repair_note = ""
        for attempt in range(2):
            prompt = dynamic_usr + (f"\nREPAIR REQUIREMENT: {repair_note}" if repair_note else "")
            res = await self._llm.complete(
                agent_slug="quill",
                static_system_prompt=static_sys,
                dynamic_user_prompt=prompt,
                role_cap_key="quill",
                max_output_tokens=350,
                expect_json=True,
            )
            if not res.ok or not res.parsed_json:
                break
            subj = str(res.parsed_json.get("subject") or "").strip()
            body = str(res.parsed_json.get("body_text") or "").strip()
            if not subj or not body:
                repair_note = "Both subject and body_text must be non-empty."
                continue
            if self._has_unresolved_placeholders(subj) or self._has_unresolved_placeholders(body):
                repair_note = "Remove all {{...}} or [INSERT...] placeholders."
                continue
            if len(body.split()) < 30:
                repair_note = "Write a complete email (>= 35 words) with greeting, context, value, and sign-off."
                continue
            if UNSUBSCRIBE_URL_PLACEHOLDER not in body:
                body = f"{body}\n\nUnsubscribe instantly: {UNSUBSCRIBE_URL_PLACEHOLDER}"
            lint_res = await self.lint_draft_payload(
                subject=subj,
                body_text=body,
                suggested_tool_url=prospect.get("suggested_tool_url"),
            )
            if int(lint_res.get("blocking_errors") or 0) == 0:
                return subj, body
            repair_note = "Fix lint blocking errors: " + "; ".join(
                str(w.get("message") or "") for w in lint_res.get("warnings", [])[:2]
            )
            if attempt == 1:
                break

        return render_draft_template(
            prospect,
            step_number=step_number,
            settings=self._settings,
            template_variant=resolved_variant,
        )

    async def generate_for_prospect(
        self,
        prospect_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Convenience wrapper for agent-triggered draft generation."""
        return await self.create_draft(
            prospect_id=prospect_id,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
