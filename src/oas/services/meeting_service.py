"""Employee Meeting Service — lean multi-agent authority & web-presence strategy discussions."""

from __future__ import annotations

import json
from typing import Any

from oas.db.uow import UoWFactory
from oas.infra.llm_gateway import LlmGateway
from oas.observability import get_logger
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_VALID_AGENTS = {"atlas", "scout", "quill", "navigator", "sentinel", "sage", "pulse", "nova", "forge"}


class MeetingService:
    """Convenes lean, grounded multi-employee meetings and emits delegated tasks."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        llm: LlmGateway,
        shared_context: SharedContextService,
        memory_rag: MemoryRagService | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._llm = llm
        self._shared_context = shared_context
        self._memory_rag = memory_rag

    async def convene_meeting(
        self,
        *,
        topic: str,
        participant_slugs: list[str] | None = None,
        called_by: str = "atlas",
        authority_digest: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self._shared_context.ensure_default_souls_seeded()
        clean_parts = [
            s.strip().lower()
            for s in (participant_slugs or ["atlas", "scout", "sage", "sentinel"])
            if s.strip().lower() in _VALID_AGENTS
        ]
        if "atlas" not in clean_parts:
            clean_parts.insert(0, "atlas")
        clean_parts = clean_parts[:4]

        async with self._uow_factory() as uow:
            profiles = {p["slug"]: p for p in await uow.agents.list_profiles()}
            meeting = await uow.agents.create_meeting(
                topic=topic,
                called_by_slug=called_by,
                participants_json=json.dumps(clean_parts),
            )
            await uow.commit()

        meeting_id = int(meeting["id"])
        for slug in clean_parts:
            await self._shared_context.set_agent_status(
                slug, status="in_meeting", current_activity=f"Meeting #{meeting_id}: {topic[:60]}"
            )

        await self._shared_context.broadcast_office_event(
            "meeting_started",
            {"meeting_id": meeting_id, "topic": topic, "participants": clean_parts},
        )

        ctx_block = await self._shared_context.build_context_window(for_agent_slug="meeting")
        rag_block = (
            await self._memory_rag.format_memory_block(
                query=topic, agent_slug="atlas", max_tokens=300
            )
            if self._memory_rag is not None
            else ""
        )
        digest_str = json.dumps(authority_digest or {}, ensure_ascii=False)[:600]

        transcript_lines: list[str] = []
        proposed_actions: list[dict[str, Any]] = []

        try:
            for idx, slug in enumerate(clean_parts):
                prof = profiles.get(slug) or {"name": slug.title(), "soul_md": "", "instructions_md": ""}
                static_sys = (
                    f"{prof['soul_md']}\n\nINSTRUCTIONS:\n{prof['instructions_md']}\n"
                    "You are in a brief company meeting. Respond in <= 120 words as JSON: "
                    '{"stance": "...", "proposed_task": {"agent_slug": "...", "title": "...", "objective": "..."} | null}'
                )
                dynamic_usr = (
                    f"MEETING TOPIC: {topic}\n"
                    f"AUTHORITY DIGEST: {digest_str}\n"
                    f"{ctx_block}\n"
                    + ("PRIOR DISCUSSION:\n" + "\n".join(transcript_lines) + "\n" if transcript_lines else "")
                    + (f"{rag_block}\n" if rag_block else "")
                )
                res = await self._llm.complete(
                    agent_slug=slug,
                    static_system_prompt=static_sys,
                    dynamic_user_prompt=dynamic_usr,
                    role_cap_key="meeting",
                    max_output_tokens=180,
                    model_override=prof.get("model_override"),
                    expect_json=True,
                )
                if res.ok and res.parsed_json:
                    stance = str(res.parsed_json.get("stance") or res.text).strip()
                    pt = res.parsed_json.get("proposed_task")
                    if isinstance(pt, dict) and pt.get("agent_slug") in _VALID_AGENTS and pt.get("title"):
                        proposed_actions.append(pt)
                elif res.ok and res.text:
                    stance = res.text.strip()
                else:
                    stance = (
                        f"[{prof['name']} deterministic note] Ready to execute assigned {slug} "
                        f"queue items aligned with '{topic}'."
                    )

                transcript_lines.append(f"{prof['name']} ({slug}): {stance}")
                async with self._uow_factory() as uow:
                    msg = await uow.agents.add_meeting_message(
                        meeting_id=meeting_id,
                        speaker_slug=slug,
                        turn_index=idx,
                        message_md=stance,
                    )
                    await uow.commit()
                await self._shared_context.broadcast_office_event(
                    "meeting_message",
                    {
                        "meeting_id": meeting_id,
                        "speaker_slug": slug,
                        "turn_index": idx,
                        "message_md": msg["message_md"],
                    },
                )

            created_tasks: list[dict[str, Any]] = []
            async with self._uow_factory() as uow:
                for act in proposed_actions[:4]:
                    t = await uow.agents.create_task(
                        assigned_agent_slug=str(act["agent_slug"]),
                        created_by_slug="atlas",
                        title=str(act["title"])[:200],
                        objective=str(act.get("objective") or act["title"]),
                        priority=65,
                        correlation_id=f"meeting-{meeting_id}",
                    )
                    created_tasks.append({"task_id": t["id"], **act})
                summary_md = "\n".join(f"- **{line}" for line in transcript_lines)
                finished = await uow.agents.finish_meeting(
                    meeting_id,
                    status="completed",
                    summary_md=summary_md,
                    action_items_json=json.dumps(created_tasks, ensure_ascii=False),
                )
                await uow.commit()

            await self._shared_context.publish(
                author_agent_slug="atlas",
                category="meeting_decision",
                entity_type="meeting",
                entity_id=meeting_id,
                summary_text=f"Meeting '{topic}' concluded with {len(created_tasks)} delegated task(s).",
                payload={"meeting_id": meeting_id, "tasks": created_tasks},
                importance=8,
                ttl_hours=168,
            )

            if self._memory_rag is not None:
                await self._memory_rag.ingest(
                    memory_type="meeting_decision",
                    author_agent="atlas",
                    entity_type="meeting",
                    entity_id=meeting_id,
                    content_text=f"Meeting '{topic}': {len(created_tasks)} actions agreed. "
                    + (transcript_lines[0][:240] if transcript_lines else ""),
                    importance=9,
                )

            # Autonomous CEO Sprint Review deterministic enforcement:
            # pause 0-win high-attempt funnels for 7d and promote top-5 gaining URLs
            ceo_pace = (authority_digest or {}).get("growth_ceo_pace") or {}
            if isinstance(ceo_pace, dict) and ceo_pace:
                async with self._uow_factory() as uow:
                    active_ctx = await uow.agents.list_context_entries(
                        categories=["funnel_cooldown", "link_target_boost"], limit=40
                    )
                existing_cooldowns: set[str] = set()
                existing_boosts: set[str] = set()
                for ce in active_ctx:
                    try:
                        cp = json.loads(ce.get("payload_json") or "{}")
                    except ValueError:
                        cp = {}
                    if not isinstance(cp, dict):
                        continue
                    if ce.get("category") == "funnel_cooldown" and cp.get("funnel"):
                        existing_cooldowns.add(str(cp["funnel"]))
                    elif ce.get("category") == "link_target_boost":
                        for item in cp.get("pages", []) or []:
                            if isinstance(item, dict) and item.get("page_url"):
                                existing_boosts.add(str(item["page_url"]))

                offpage_roi = (ceo_pace.get("channel_roi_30d") or {}).get("offpage_funnels") or {}
                for fn, stats in offpage_roi.items():
                    if not isinstance(stats, dict):
                        continue
                    if (
                        int(stats.get("attempts_30d") or 0) >= 10
                        and int(stats.get("wins_30d") or 0) == 0
                        and fn not in existing_cooldowns
                    ):
                        await self._shared_context.publish(
                            author_agent_slug="atlas",
                            category="funnel_cooldown",
                            entity_type="meeting",
                            entity_id=meeting_id,
                            summary_text=f"CEO Sprint Review paused zero-ROI funnel '{fn}' for 7d.",
                            payload={"funnel": fn, "attempts_30d": stats.get("attempts_30d"), "wins_30d": 0},
                            importance=8,
                            ttl_hours=168,
                        )
                new_gainers = [
                    g
                    for g in (ceo_pace.get("top_5_gaining_urls") or [])
                    if isinstance(g, dict) and g.get("page_url") and str(g["page_url"]) not in existing_boosts
                ]
                if new_gainers:
                    await self._shared_context.publish(
                        author_agent_slug="atlas",
                        category="link_target_boost",
                        entity_type="meeting",
                        entity_id=meeting_id,
                        summary_text=f"CEO Sprint Review promoted {len(new_gainers)} top-gaining URL(s) for backlinks.",
                        payload={"pages": new_gainers},
                        importance=8,
                        ttl_hours=168,
                    )

            await self._shared_context.broadcast_office_event(
                "meeting_ended",
                {"meeting_id": meeting_id, "tasks_created": len(created_tasks)},
            )
            return finished or {"id": meeting_id, "status": "completed"}
        finally:
            for slug in clean_parts:
                await self._shared_context.set_agent_status(slug, status="idle", current_activity=None)
