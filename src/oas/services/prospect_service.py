"""Prospect CRM service enforcing suppression and audit logging."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from oas.db.models import Prospect
from oas.db.uow import UoWFactory
from oas.domain.enums import ProspectStatus
from oas.domain.errors import ConflictError, NotFoundError, PolicyDeniedError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.observability import GUARDRAIL_DENIALS_TOTAL


class ProspectService:
    """Manage outreach prospect lifecycle and manual CRUD."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def list_prospects(
        self,
        *,
        status: str | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.prospects.list_filtered(
                status=status, domain=domain, search=search, limit=limit, offset=offset
            )

    async def get_prospect_detail(self, prospect_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
            if prospect is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")
            drafts, _ = await uow.drafts.list_filtered(status="all", active_only=False, limit=100)
            replies, _ = await uow.replies.list_filtered(limit=100)
        return {
            "prospect": prospect,
            "drafts": [d for d in drafts if d["prospect_id"] == prospect_id],
            "replies": [r for r in replies if r["prospect_id"] == prospect_id],
        }

    async def create_prospect(
        self,
        *,
        target_url: str,
        contact_email: str | None,
        contact_name: str | None = None,
        contact_role: str | None = None,
        broken_url: str | None = None,
        page_title: str | None = None,
        page_section: str | None = None,
        anchor_text: str | None = None,
        suggested_tool_slug: str | None = None,
        suggested_tool_url: str | None = None,
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        domain = urlparse(target_url.strip()).netloc.lower().split(":", 1)[0]
        email_norm = contact_email.strip().lower() if contact_email else None

        async with self._uow_factory() as uow:
            existing = await uow.prospects.find_by_target_and_broken(target_url.strip(), broken_url)
            if existing is not None:
                raise ConflictError(f"Prospect already exists (#{existing['id']})")

            sup_matches = await uow.suppression.find_matching_values(email_norm or domain)
            if email_norm and domain:
                sup_matches |= await uow.suppression.find_matching_values(domain)

            decision = GuardrailPolicyEngine.evaluate(
                "prospect.create",
                PolicyContext(
                    actor_id=actor_id,
                    target_email=email_norm,
                    target_domain=domain,
                    suppressed_values=sup_matches,
                ),
                RuntimeConfig(),
            )
            if not decision.allowed:
                GUARDRAIL_DENIALS_TOTAL.labels(action="prospect.create", code=decision.code).inc()
                raise PolicyDeniedError(decision.code, decision.reason)

            status = (
                ProspectStatus.QUALIFIED.value
                if email_norm
                else ProspectStatus.NEEDS_REVIEW.value
            )
            created = await uow.prospects.create(
                Prospect(
                    domain=domain,
                    target_url=target_url.strip(),
                    broken_url=broken_url.strip() if broken_url else None,
                    page_title=page_title,
                    page_section=page_section,
                    anchor_text=anchor_text,
                    suggested_tool_slug=suggested_tool_slug,
                    suggested_tool_url=suggested_tool_url,
                    contact_email=email_norm,
                    contact_name=contact_name,
                    contact_role=contact_role,
                    contact_source="manual",
                    contact_confidence=1.0 if email_norm else 0.0,
                    status=status,
                    notes=notes,
                )
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.created",
                entity_type="prospect",
                entity_id=created["id"],
                after=created,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "prospect.created", "payload": created})
        return created

    async def update_prospect(
        self,
        prospect_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            before = await uow.prospects.get_by_id(prospect_id)
            if before is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")
            if "contact_email" in updates and updates["contact_email"]:
                email_norm = str(updates["contact_email"]).strip().lower()
                updates["contact_email"] = email_norm
                sup = await uow.suppression.find_matching_values(email_norm)
                if sup:
                    raise PolicyDeniedError(
                        "SUPPRESSED_TARGET", f"Email '{email_norm}' is suppressed"
                    )
            after = await uow.prospects.update_fields(prospect_id, **updates)
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.updated",
                entity_type="prospect",
                entity_id=prospect_id,
                before=before,
                after=after,
            )
        return after

    async def delete_prospect(
        self,
        prospect_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> bool:
        async with self._uow_factory() as uow:
            before = await uow.prospects.get_by_id(prospect_id)
            if before is None:
                return False
            deleted = await uow.prospects.delete_by_id(prospect_id)
            if deleted:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="prospect.deleted",
                    entity_type="prospect",
                    entity_id=prospect_id,
                    before=before,
                )
        return deleted
