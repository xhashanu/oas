"""Connected role-sliced Shared Context Window & live Office Room event publisher."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from oas.agents.souls import DEFAULT_AGENT_SOULS
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.infra.redis_client import EventBusClient
from oas.observability import get_logger

logger = get_logger(__name__)

_ROLE_CONTEXT_BUDGETS: dict[str, int] = {
    "quill": 600,
    "pulse": 500,
    "scout": 1000,
    "sage": 1000,
    "nova": 1000,
    "forge": 900,
    "navigator": 800,
    "sentinel": 600,
    "atlas": 1800,
    "meeting": 1800,
}

_ROLE_CONTEXT_CATEGORIES: dict[str, list[str]] = {
    "quill": ["draft_context", "discovery", "keyword_opportunity", "link_target_boost", "authority_metric", "meeting_decision"],
    "pulse": ["discovery", "authority_metric", "meeting_decision", "blocker"],
    "scout": ["keyword_opportunity", "link_target_boost", "authority_metric", "meeting_decision", "discovery"],
    "sage": ["keyword_opportunity", "authority_metric", "meeting_decision", "blocker", "funnel_audit", "cycle_drawback"],
    "nova": ["keyword_opportunity", "authority_metric", "meeting_decision", "blocker", "funnel_audit", "cycle_drawback"],
    "forge": ["link_target_boost", "discovery", "funnel_audit", "blocker", "meeting_decision", "cycle_drawback"],
    "navigator": ["browser_outcome", "funnel_audit", "blocker", "link_target_boost"],
    "sentinel": ["browser_outcome", "funnel_audit", "authority_metric"],
    "atlas": [
        "keyword_opportunity",
        "link_target_boost",
        "authority_metric",
        "discovery",
        "draft_context",
        "browser_outcome",
        "funnel_audit",
        "meeting_decision",
        "blocker",
        "cycle_drawback",
        "office_brief_report",
    ],
    "meeting": [
        "keyword_opportunity",
        "link_target_boost",
        "authority_metric",
        "discovery",
        "funnel_audit",
        "meeting_decision",
        "blocker",
        "cycle_drawback",
        "office_brief_report",
    ],
}


class SharedContextService:
    """Manages agent soul seeding, live employee status, and role-sliced shared context."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        bus: EventBusClient,
    ) -> None:
        self._uow_factory = uow_factory
        self._bus = bus

    async def ensure_default_souls_seeded(self) -> list[dict[str, Any]]:
        async with self._uow_factory() as uow:
            for spec in DEFAULT_AGENT_SOULS:
                await uow.agents.upsert_profile(
                    slug=spec.slug,
                    name=spec.name,
                    role_title=spec.role_title,
                    department=spec.department,
                    is_orchestrator=spec.is_orchestrator,
                    soul_md=spec.soul_md,
                    instructions_md=spec.instructions_md,
                    daily_token_cap=spec.daily_token_cap,
                )
            await uow.commit()
            return await uow.agents.list_profiles()

    async def broadcast_office_event(self, event_type: str, payload: dict[str, Any]) -> None:
        try:
            await self._bus.publish(
                "office_event",
                {
                    "event_type": event_type,
                    "timestamp": utcnow().isoformat(),
                    **payload,
                },
            )
        except Exception:
            pass

    async def set_agent_status(
        self,
        slug: str,
        *,
        status: str,
        current_task_id: int | None = None,
        current_activity: str | None = None,
    ) -> None:
        async with self._uow_factory() as uow:
            await uow.agents.set_status(
                slug,
                status=status,
                current_task_id=current_task_id,
                current_activity=current_activity,
            )
            await uow.commit()
        await self.broadcast_office_event(
            "agent_status",
            {
                "agent_slug": slug,
                "status": status,
                "current_task_id": current_task_id,
                "current_activity": current_activity,
            },
        )

    async def publish(
        self,
        *,
        author_agent_slug: str,
        category: str,
        summary_text: str,
        payload: dict[str, Any] | None = None,
        importance: int = 5,
        entity_type: str | None = None,
        entity_id: int | None = None,
        ttl_hours: int | None = None,
    ) -> dict[str, Any]:
        expires_at = (utcnow() + timedelta(hours=ttl_hours)) if ttl_hours else None
        async with self._uow_factory() as uow:
            entry = await uow.agents.add_context_entry(
                author_agent_slug=author_agent_slug,
                category=category,
                summary_text=summary_text[:500],
                payload_json=json.dumps(payload or {}, ensure_ascii=False),
                importance=importance,
                entity_type=entity_type,
                entity_id=entity_id,
                expires_at=expires_at,
            )
            await uow.commit()
        await self.broadcast_office_event(
            "context_published",
            {
                "id": entry["id"],
                "author_agent_slug": author_agent_slug,
                "category": category,
                "summary_text": entry["summary_text"],
                "importance": entry["importance"],
            },
        )
        return entry

    async def build_context_window(
        self,
        *,
        for_agent_slug: str,
        token_budget: int | None = None,
    ) -> str:
        slug = for_agent_slug.strip().lower()
        budget = token_budget or _ROLE_CONTEXT_BUDGETS.get(slug, 800)
        cats = _ROLE_CONTEXT_CATEGORIES.get(slug)

        async with self._uow_factory() as uow:
            entries = await uow.agents.list_context_entries(categories=cats, limit=25)

        if not entries:
            return "SHARED CONTEXT WINDOW: (no active entries)"

        lines = [f"SHARED CONTEXT WINDOW (role={slug}):"]
        used_tokens = 12
        for entry in entries:
            line = f"- [{entry['category']}] ({entry['author_agent_slug']}): {entry['summary_text']}"
            est_tok = max(8, len(line) // 4)
            if used_tokens + est_tok > budget and len(lines) > 1:
                break
            lines.append(line)
            used_tokens += est_tok
        return "\n".join(lines)
