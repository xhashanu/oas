"""Prospect CRM service enforcing suppression and audit logging."""

from __future__ import annotations

import json
from typing import Any

from oas.db.models import Prospect, utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import EmailVerificationStatus, ProspectStatus
from oas.domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.domain.urls import canonical_domain, clean_url, compute_prospect_canonical_key
from oas.infra.email_verifier import infer_email_pattern
from oas.observability import GUARDRAIL_DENIALS_TOTAL
from oas.services.discovery_service import schedule_won_link_checks_in_uow
from oas.services.domain_prospect_service import ensure_target_domain_in_uow


class ProspectService:
    """Manage outreach prospect lifecycle and manual CRUD."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def list_prospects(
        self,
        *,
        status: str | None = None,
        verification_status: str | None = None,
        discovery_mode: str | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.prospects.list_filtered(
                status=status,
                verification_status=verification_status,
                discovery_mode=discovery_mode,
                domain=domain,
                search=search,
                limit=limit,
                offset=offset,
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
        discovery_mode: str = "broken_link",
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        clean_target = clean_url(target_url)
        clean_broken = clean_url(broken_url) if broken_url else None
        domain = canonical_domain(clean_target)
        canon_key = compute_prospect_canonical_key(clean_target, clean_broken)
        email_norm = contact_email.strip().lower() if contact_email else None

        async with self._uow_factory() as uow:
            existing = await uow.prospects.find_by_canonical_key(canon_key)
            if existing is None:
                existing = await uow.prospects.find_by_target_and_broken(
                    clean_target, clean_broken
                )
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
            td = await ensure_target_domain_in_uow(
                uow,
                domain,
                display_name=page_title[:255] if page_title else None,
            )
            created = await uow.prospects.create(
                Prospect(
                    target_domain_id=int(td["id"]) if td else None,
                    domain=domain,
                    target_url=clean_target,
                    broken_url=clean_broken,
                    canonical_key=canon_key,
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
                    discovery_mode=discovery_mode,
                    status=status,
                    notes=notes,
                )
            )
            if email_norm and contact_name and domain:
                pat = infer_email_pattern(contact_name, email_norm)
                if pat:
                    await uow.domain_intel.upsert_intel(
                        domain, learned_pattern=pat, pattern_confidence=0.8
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

    async def promote_secondary_contact(
        self,
        prospect_id: int,
        *,
        email: str,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Promote a stored secondary contact to primary contact_email on a prospect."""
        email_norm = email.strip().lower()
        if not email_norm:
            raise ValidationError("email is required")

        async with self._uow_factory() as uow:
            before = await uow.prospects.get_by_id(prospect_id)
            if before is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")

            sup = await uow.suppression.find_matching_values(email_norm)
            if sup:
                raise PolicyDeniedError("SUPPRESSED_TARGET", f"Email '{email_norm}' is suppressed")

            sec_list: list[dict[str, Any]] = [
                dict(c)
                for c in (before.get("secondary_contacts") or [])
                if isinstance(c, dict) and c.get("email")
            ]
            chosen = next(
                (c for c in sec_list if str(c["email"]).strip().lower() == email_norm),
                None,
            )
            if chosen is None:
                raise NotFoundError(
                    f"Secondary contact '{email_norm}' not found on prospect #{prospect_id}"
                )

            remaining = [
                c for c in sec_list if str(c["email"]).strip().lower() != email_norm
            ]
            prev_primary = str(before.get("contact_email") or "").strip().lower()
            if prev_primary and prev_primary != email_norm:
                remaining.append(
                    {
                        "email": prev_primary,
                        "name": before.get("contact_name"),
                        "source": before.get("contact_source") or "previous_primary",
                        "confidence": float(before.get("contact_confidence") or 0.0),
                    }
                )

            after = await uow.prospects.update_fields(
                prospect_id,
                contact_email=email_norm,
                contact_name=chosen.get("name"),
                contact_source=str(chosen.get("source") or "secondary_promoted"),
                contact_confidence=float(chosen.get("confidence") or 0.7),
                email_verification_status=EmailVerificationStatus.GUESS.value,
                email_verification_provider=None,
                email_verified_at=None,
                email_verification_detail="Promoted from secondary contact; verification recommended",
                secondary_contacts_json=json.dumps(remaining),
                updated_at=utcnow(),
            )
            assert after is not None

            domain = canonical_domain(str(before.get("domain") or before.get("target_url") or ""))
            if chosen.get("name") and domain:
                pat = infer_email_pattern(str(chosen["name"]), email_norm)
                if pat:
                    await uow.domain_intel.upsert_intel(
                        domain, learned_pattern=pat, pattern_confidence=0.8
                    )

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.contact_promoted",
                entity_type="prospect",
                entity_id=prospect_id,
                before={"contact_email": prev_primary},
                after={"contact_email": email_norm, "secondary_contacts": remaining},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "prospect.updated", "payload": after})
        return after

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
            if (
                updates.get("status") == ProspectStatus.WON.value
                and before.get("status") != ProspectStatus.WON.value
            ):
                await schedule_won_link_checks_in_uow(uow, prospect_id=prospect_id)
                after = await uow.prospects.get_by_id(prospect_id)
                assert after is not None
            if after.get("target_domain_id"):
                await uow.target_domains.recompute_link_counts(int(after["target_domain_id"]))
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
