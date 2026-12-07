"""Gmail delta inbox sync, 3-tier thread correlation, DSN bounce triage, and reply handling."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

import httpx

from oas.config import Settings
from oas.db.models import Reply, utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    ProspectStatus,
    ReplyAction,
    ReplyClassification,
    SuppressionEntryType,
    SuppressionReason,
)
from oas.domain.errors import NotFoundError, ValidationError
from oas.infra.gmail_client import WorkspaceApiClient
from oas.observability import get_logger
from oas.services.config_service import ConfigService
from oas.services.updater_service import UpdaterService

logger = get_logger(__name__)

_OPT_OUT_RE = re.compile(
    r"\b(?:unsubscribe|remove me|take me off|do not contact|stop emailing|opt[\s-]?out)\b",
    re.IGNORECASE,
)
_OOO_RE = re.compile(
    r"\b(?:out of (?:the )?office|auto[\s-]?reply|automatic reply|away until|on vacation)\b",
    re.IGNORECASE,
)
_MSGID_TOKEN_RE = re.compile(r"<[^>]+>")


def classify_message_deterministic(parsed: dict[str, Any]) -> tuple[ReplyClassification, float]:
    """High-precision deterministic classifier for bounces, OOO, and explicit opt-outs."""
    dsn = parsed.get("dsn")
    if dsn:
        if dsn.get("bounce_type") == "hard":
            return ReplyClassification.HARD_BOUNCE, 1.0
        return ReplyClassification.SOFT_BOUNCE, 0.95

    auto_sub = str(parsed.get("auto_submitted") or "")
    x_auto = str(parsed.get("x_autoreply") or "")
    subject = str(parsed.get("subject") or "")
    body = str(parsed.get("body_text") or "")

    if "auto-replied" in auto_sub or x_auto or _OOO_RE.search(f"{subject}\n{body}"):
        return ReplyClassification.OOO, 0.95

    if _OPT_OUT_RE.search(f"{subject}\n{body}"):
        return ReplyClassification.OPT_OUT, 0.95

    return ReplyClassification.UNCLASSIFIED, 0.0


class InboxService:
    """Sync Gmail history deltas, correlate threads, auto-suppress, and triage replies."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        gmail_client: WorkspaceApiClient,
        config_service: ConfigService,
        updater_service: UpdaterService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._gmail = gmail_client
        self._config_service = config_service
        self._updater = updater_service
        self._http = http_client

    async def _classify_with_optional_llm(self, subject: str, body: str) -> tuple[ReplyClassification, float]:
        if not self._settings.llm_api_key:
            return ReplyClassification.UNCLASSIFIED, 0.0
        url = f"{self._settings.llm_base_url.rstrip('/')}/chat/completions"
        client = self._http or httpx.AsyncClient(timeout=15.0)
        close_after = self._http is None
        try:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {self._settings.llm_api_key.get_secret_value()}"},
                json={
                    "model": self._settings.llm_model,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Classify this outreach reply strictly into JSON: "
                                '{"classification": "positive|question|feature_request|opt_out|other", "confidence": 0.0-1.0}.'
                            ),
                        },
                        {"role": "user", "content": f"Subject: {subject}\n\nBody:\n{body[:2000]}"},
                    ],
                },
            )
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(raw)
            cls_val = ReplyClassification(str(data.get("classification", "other")))
            conf = max(0.0, min(1.0, float(data.get("confidence", 0.7))))
            return cls_val, conf
        except Exception as exc:
            logger.warning("llm_reply_classification_failed", error=str(exc))
            return ReplyClassification.UNCLASSIFIED, 0.0
        finally:
            if close_after:
                await client.aclose()

    async def sync_account(
        self,
        *,
        account_label: str,
        actor_id: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Execute incremental Gmail history.list sync for a workspace account."""
        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_label(account_label.strip())
            if acct is None:
                raise NotFoundError(f"Workspace account '{account_label}' not found")
            account_id = acct.id
            owner_email = acct.email_address
            start_history_id = acct.gmail_history_id

        sync_data = await self._gmail.sync_inbox_delta(
            account_id=account_id,
            owner_email=owner_email,
            start_history_id=start_history_id,
        )

        new_replies: list[dict[str, Any]] = []
        suppressed_count = 0
        bounces_count = 0

        cfg = await self._config_service.get_runtime_config()

        for msg in sync_data["messages"]:
            classification, confidence = classify_message_deterministic(msg)
            if classification == ReplyClassification.UNCLASSIFIED:
                classification, confidence = await self._classify_with_optional_llm(
                    msg["subject"], msg["body_text"]
                )

            candidate_ids: list[str] = []
            for hdr in (msg.get("in_reply_to"), msg.get("references_header")):
                if hdr:
                    candidate_ids.extend(_MSGID_TOKEN_RE.findall(str(hdr)))
            if msg.get("dsn") and msg["dsn"].get("original_message_id"):
                candidate_ids.append(str(msg["dsn"]["original_message_id"]))

            dsn_recip = (msg.get("dsn") or {}).get("final_recipient")
            corr_email = dsn_recip or msg["from_email"]

            async with self._uow_factory() as uow:
                if await uow.replies.exists_by_gmail_or_message_id(
                    msg["gmail_message_id"], msg["message_id"]
                ):
                    continue

                matched_sent = await uow.outreach.find_for_reply_correlation(
                    gmail_thread_id=msg.get("gmail_thread_id"),
                    candidate_message_ids=candidate_ids,
                    from_email=corr_email,
                )
                email_sent_id = int(matched_sent["id"]) if matched_sent else None
                prospect_id = int(matched_sent["prospect_id"]) if matched_sent else None

                reply_status = "new"
                action_taken: str | None = None
                if classification in {
                    ReplyClassification.OPT_OUT,
                    ReplyClassification.HARD_BOUNCE,
                    ReplyClassification.SOFT_BOUNCE,
                }:
                    reply_status = "handled"

                created_reply = await uow.replies.create(
                    Reply(
                        email_sent_id=email_sent_id,
                        prospect_id=prospect_id,
                        workspace_account_id=account_id,
                        gmail_message_id=msg["gmail_message_id"],
                        gmail_thread_id=msg.get("gmail_thread_id"),
                        message_id=msg["message_id"],
                        in_reply_to=msg.get("in_reply_to"),
                        references_header=msg.get("references_header"),
                        from_email=msg["from_email"],
                        subject=msg["subject"],
                        body_text=msg["body_text"],
                        classification=classification.value,
                        confidence=confidence,
                        status=reply_status,
                        received_at=msg["received_at"],
                    )
                )

                # Safe automated side effects inside transaction
                if classification == ReplyClassification.OPT_OUT:
                    target_addr = (matched_sent["to_email"] if matched_sent else msg["from_email"]).lower()
                    await uow.suppression.upsert_entry(
                        entry_type=SuppressionEntryType.EMAIL.value,
                        value=target_addr,
                        reason=SuppressionReason.OPT_OUT.value,
                        source_ref=f"reply:{created_reply['id']}",
                    )
                    suppressed_count += 1
                    action_taken = "auto_suppressed"
                    if prospect_id is not None:
                        cancelled_ids = await uow.drafts.cancel_for_prospect(prospect_id)
                        await uow.jobs.cancel_queued_send_jobs_for_drafts(cancelled_ids)
                        await uow.prospects.update_fields(
                            prospect_id, status=ProspectStatus.SUPPRESSED.value
                        )

                elif classification == ReplyClassification.HARD_BOUNCE:
                    bounces_count += 1
                    action_taken = "auto_hard_bounce"
                    if email_sent_id is not None and matched_sent is not None:
                        diag = str((msg.get("dsn") or {}).get("diagnostic") or "5.x.x bounce")
                        await uow.outreach.mark_bounced(
                            email_sent_id, bounce_type="hard", diagnostic=diag
                        )
                        target_addr = str(matched_sent["to_email"]).lower()
                        await uow.suppression.upsert_entry(
                            entry_type=SuppressionEntryType.EMAIL.value,
                            value=target_addr,
                            reason=SuppressionReason.HARD_BOUNCE.value,
                            source_ref=f"reply:{created_reply['id']}",
                        )
                    if prospect_id is not None:
                        cancelled_ids = await uow.drafts.cancel_for_prospect(prospect_id)
                        await uow.jobs.cancel_queued_send_jobs_for_drafts(cancelled_ids)
                        await uow.prospects.update_fields(
                            prospect_id, status=ProspectStatus.SUPPRESSED.value
                        )
                    # Evaluate rolling 7d bounce breaker immediately
                    bounced_7d, total_7d = await uow.outreach.bounce_stats_since(
                        account_id, utcnow() - timedelta(days=7)
                    )
                    pct = (bounced_7d / total_7d * 100.0) if total_7d > 0 else 0.0
                    if pct >= cfg.bounce_rate_breaker_pct:
                        await uow.config.set_keys(
                            {
                                "outbound_paused": True,
                                "pause_reason": f"Auto-paused by DSN bounce breaker ({pct:.2f}%)",
                            },
                            actor_id="system:bounce_breaker",
                        )
                        await uow.outbox.emit(
                            "telegram.alert",
                            {
                                "severity": "critical",
                                "title": "Bounce Circuit Breaker Tripped",
                                "details": f"Account {account_label} hit {pct:.2f}% 7d bounce rate",
                            },
                        )

                elif classification == ReplyClassification.SOFT_BOUNCE and email_sent_id is not None:
                    bounces_count += 1
                    await uow.outreach.mark_bounced(
                        email_sent_id,
                        bounce_type="soft",
                        diagnostic=str((msg.get("dsn") or {}).get("diagnostic") or "4.x.x soft bounce"),
                    )

                elif classification in {
                    ReplyClassification.POSITIVE,
                    ReplyClassification.QUESTION,
                    ReplyClassification.FEATURE_REQUEST,
                    ReplyClassification.UNCLASSIFIED,
                }:
                    if prospect_id is not None:
                        cancelled_ids = await uow.drafts.cancel_for_prospect(prospect_id)
                        await uow.jobs.cancel_queued_send_jobs_for_drafts(cancelled_ids)
                        await uow.prospects.update_fields(
                            prospect_id, status=ProspectStatus.REPLIED.value
                        )
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "info",
                            "title": f"Reply #{created_reply['id']} ({classification.value})",
                            "details": f"From: {msg['from_email']}\nSubject: {msg['subject']}",
                        },
                    )

                if action_taken:
                    await uow.replies.mark_handled(
                        int(created_reply["id"]),
                        actor_id="system:inbox_sync",
                        action_taken=action_taken,
                    )
                await uow.outbox.emit(
                    "ws.broadcast", {"type": "reply.received", "payload": created_reply}
                )
                new_replies.append(created_reply)

        async with self._uow_factory() as uow:
            await uow.workspaces.update_fields(
                account_id,
                gmail_history_id=sync_data["new_history_id"],
                last_synced_at=utcnow(),
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="agent:mcp",
                action="workspace.inbox_synced",
                entity_type="workspace_account",
                entity_id=account_id,
                after={
                    "history_id": sync_data["new_history_id"],
                    "new_messages": len(new_replies),
                    "auto_suppressed": suppressed_count,
                    "bounces": bounces_count,
                },
            )

        return {
            "account_label": account_label,
            "seeded": sync_data["seeded"],
            "history_id": sync_data["new_history_id"],
            "processed": len(new_replies),
            "auto_suppressed": suppressed_count,
            "bounces": bounces_count,
            "replies": [
                {
                    "id": r["id"],
                    "from_email": r["from_email"],
                    "subject": r["subject"],
                    "classification": r["classification"],
                    "status": r["status"],
                    "prospect_id": r["prospect_id"],
                }
                for r in new_replies
            ],
        }

    async def list_replies(
        self,
        *,
        classification: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.replies.list_filtered(
                classification=classification, status=status, limit=limit, offset=offset
            )

    async def handle_reply(
        self,
        reply_id: int,
        *,
        action: ReplyAction,
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            reply = await uow.replies.get_by_id(reply_id)
            if reply is None:
                raise NotFoundError(f"Reply #{reply_id} not found")

            prospect_id = reply.get("prospect_id")
            if action == ReplyAction.SUPPRESS:
                await uow.suppression.upsert_entry(
                    entry_type=SuppressionEntryType.EMAIL.value,
                    value=str(reply["from_email"]).lower(),
                    reason=SuppressionReason.OPT_OUT.value,
                    source_ref=f"reply:{reply_id}",
                )
                if prospect_id is not None:
                    cancelled = await uow.drafts.cancel_for_prospect(int(prospect_id))
                    await uow.jobs.cancel_queued_send_jobs_for_drafts(cancelled)
                    await uow.prospects.update_fields(
                        int(prospect_id), status=ProspectStatus.SUPPRESSED.value
                    )

            elif action == ReplyAction.LOG_WIN:
                if prospect_id is not None:
                    await uow.prospects.update_fields(
                        int(prospect_id), status=ProspectStatus.WON.value
                    )

            elif action == ReplyAction.INVOKE_UPDATER:
                if self._updater is None:
                    raise ValidationError("Updater service unavailable")
                await uow.jobs.enqueue(
                    job_type="deploy_pr",
                    payload_json=json.dumps(
                        {
                            "reply_id": reply_id,
                            "prospect_id": prospect_id,
                            "title": f"Partner feedback: {str(reply.get('subject') or 'Update')[:70]}",
                            "description": notes or str(reply["body_text"])[:1000],
                            "affected_urls": [reply.get("target_url") or ""],
                        }
                    ),
                    priority=75,
                )

            elif action in {ReplyAction.DRAFT_HUMAN_REPLY, ReplyAction.IGNORE}:
                pass

            updated = await uow.replies.mark_handled(
                reply_id, actor_id=actor_id, action_taken=action.value
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action=f"reply.{action.value}",
                entity_type="reply",
                entity_id=reply_id,
                after={"action": action.value, "notes": notes},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "reply.handled", "payload": updated})

        return dict(updated or {})
