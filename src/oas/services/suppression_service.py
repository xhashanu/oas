"""Suppression list and RFC 8058 One-Click Unsubscribe service."""

from __future__ import annotations

from typing import Any

from oas.db.uow import UoWFactory
from oas.domain.enums import SuppressionEntryType, SuppressionReason
from oas.domain.errors import NotFoundError
from oas.domain.guardrails import extract_domain_chain


def mask_email_address(email: str) -> str:
    """Return privacy-preserving masked email for scanner-safe GET /u/{token} confirmation."""
    cleaned = email.strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    elif len(local) == 2:
        masked_local = f"{local[0]}*"
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


class SuppressionService:
    """Manage email/domain suppressions and RFC 8058 one-click opt-outs."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def check(self, email_or_domain: str) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            matches = await uow.suppression.find_matching_values(email_or_domain)
        return {
            "query": email_or_domain.strip().lower(),
            "chain": extract_domain_chain(email_or_domain),
            "suppressed": len(matches) > 0,
            "matches": sorted(matches),
        }

    async def list_entries(self, *, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.suppression.list_all(limit=limit, offset=offset)

    async def add_entry(
        self,
        *,
        value: str,
        reason: SuppressionReason | str,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
        source_ref: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        normalized = value.strip().lower()
        entry_type = (
            SuppressionEntryType.EMAIL.value if "@" in normalized else SuppressionEntryType.DOMAIN.value
        )
        reason_str = reason.value if isinstance(reason, SuppressionReason) else str(reason)

        async with self._uow_factory() as uow:
            entry, created = await uow.suppression.upsert_entry(
                entry_type=entry_type,
                value=normalized,
                reason=reason_str,
                source_ref=source_ref or actor_id,
            )
            if created:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="suppression.added",
                    entity_type="suppression_list",
                    entity_id=entry["id"],
                    after=entry,
                )
        return entry, created

    async def remove_entry(
        self,
        entry_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> bool:
        async with self._uow_factory() as uow:
            removed = await uow.suppression.delete_by_id(entry_id)
            if removed:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="suppression.removed",
                    entity_type="suppression_list",
                    entity_id=entry_id,
                )
        return removed

    async def get_masked_unsubscribe_target(self, token: str) -> dict[str, Any]:
        """Read-only lookup for GET /u/{token} (never mutates DB state)."""
        async with self._uow_factory() as uow:
            email_row = await uow.outreach.get_by_unsubscribe_token(token)
            if email_row is None:
                raise NotFoundError("Unsubscribe link not found")
            matches = await uow.suppression.find_matching_values(email_row["to_email"])
        return {
            "masked_email": mask_email_address(str(email_row["to_email"])),
            "already_unsubscribed": len(matches) > 0,
        }

    async def suppress_by_unsubscribe_token(
        self,
        token: str,
        *,
        correlation_id: str,
    ) -> dict[str, Any]:
        """
        Idempotently process an RFC 8058 POST /u/{token} opt-out inside one transaction:
        add recipient to suppression_list, cancel pending/approved/queued drafts and jobs,
        mark prospect suppressed, and emit audit + outbox records.
        """
        async with self._uow_factory() as uow:
            email_row = await uow.outreach.get_by_unsubscribe_token(token)
            if email_row is None:
                raise NotFoundError("Unsubscribe link not found")

            recipient = str(email_row["to_email"]).strip().lower()
            raw_pid = email_row.get("prospect_id")
            prospect_id = int(raw_pid) if raw_pid is not None else None

            entry, created = await uow.suppression.upsert_entry(
                entry_type=SuppressionEntryType.EMAIL.value,
                value=recipient,
                reason=SuppressionReason.OPT_OUT.value,
                source_ref="rfc8058_one_click",
            )
            cancelled_draft_ids: list[int] = []
            cancelled_jobs = 0
            if prospect_id is not None:
                cancelled_draft_ids = await uow.drafts.cancel_for_prospect(prospect_id)
                cancelled_jobs = await uow.jobs.cancel_queued_send_jobs_for_drafts(
                    cancelled_draft_ids
                )
                await uow.prospects.update_fields(prospect_id, status="suppressed")

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=f"unsubscribe_token:{token[:8]}",
                actor_scope="public:rfc8058",
                action="suppression.one_click_opt_out",
                entity_type="prospect" if prospect_id is not None else "suppression_list",
                entity_id=prospect_id if prospect_id is not None else int(entry["id"]),
                after={
                    "email": recipient,
                    "created": created,
                    "cancelled_draft_ids": cancelled_draft_ids,
                    "cancelled_jobs": cancelled_jobs,
                },
            )
            if created:
                await uow.outbox.emit(
                    "ws.broadcast",
                    {
                        "type": "suppression.added",
                        "payload": {"value": recipient, "prospect_id": prospect_id},
                    },
                )

        return {
            "unsubscribed": True,
            "masked_email": mask_email_address(recipient),
            "suppression_id": entry["id"],
            "cancelled_drafts": len(cancelled_draft_ids),
            "cancelled_jobs": cancelled_jobs,
        }
