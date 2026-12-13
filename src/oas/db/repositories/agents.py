"""Repositories for autonomous agents, tasks, shared context, meetings, LLM usage, and RAG memory."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from oas.db.models import (
    AgentMeeting,
    AgentMeetingMessage,
    AgentMemoryChunk,
    AgentProfile,
    AgentTask,
    AgentTaskCycle,
    LlmUsageLedger,
    SharedContextEntry,
    utcnow,
)


def _profile_dict(row: AgentProfile) -> dict[str, Any]:
    return {
        "id": row.id,
        "slug": row.slug,
        "name": row.name,
        "role_title": row.role_title,
        "department": row.department,
        "is_orchestrator": bool(row.is_orchestrator),
        "enabled": bool(row.enabled),
        "soul_md": row.soul_md,
        "instructions_md": row.instructions_md,
        "model_override": row.model_override,
        "daily_token_cap": int(row.daily_token_cap),
        "status": row.status,
        "current_task_id": row.current_task_id,
        "current_activity": row.current_activity,
        "last_heartbeat_at": row.last_heartbeat_at,
        "updated_at": row.updated_at,
    }


def _task_dict(row: AgentTask) -> dict[str, Any]:
    return {
        "id": row.id,
        "parent_task_id": row.parent_task_id,
        "assigned_agent_slug": row.assigned_agent_slug,
        "created_by_slug": row.created_by_slug,
        "title": row.title,
        "objective": row.objective,
        "input_json": row.input_json,
        "output_json": row.output_json,
        "priority": int(row.priority),
        "status": row.status,
        "correlation_id": row.correlation_id,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "error_message": row.error_message,
        "created_at": row.created_at,
    }


def _context_dict(row: SharedContextEntry) -> dict[str, Any]:
    return {
        "id": row.id,
        "author_agent_slug": row.author_agent_slug,
        "category": row.category,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "summary_text": row.summary_text,
        "payload_json": row.payload_json,
        "importance": int(row.importance),
        "expires_at": row.expires_at,
        "created_at": row.created_at,
    }


def _cycle_dict(row: AgentTaskCycle) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "parent_cycle_id": row.parent_cycle_id,
        "agent_slug": row.agent_slug,
        "channel": row.channel,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "iteration": int(row.iteration),
        "max_iterations": int(row.max_iterations),
        "assigned_task_json": row.assigned_task_json,
        "aimed_result_json": row.aimed_result_json,
        "baseline_snapshot_json": row.baseline_snapshot_json,
        "gained_result_json": row.gained_result_json,
        "drawback_json": row.drawback_json,
        "reevaluation_verdict": row.reevaluation_verdict,
        "reevaluation_phase": row.reevaluation_phase,
        "reevaluation_due_at": row.reevaluation_due_at,
        "evaluated_at": row.evaluated_at,
        "cooldown_until": row.cooldown_until,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _meeting_dict(row: AgentMeeting) -> dict[str, Any]:
    return {
        "id": row.id,
        "topic": row.topic,
        "called_by_slug": row.called_by_slug,
        "status": row.status,
        "participants_json": row.participants_json,
        "summary_md": row.summary_md,
        "action_items_json": row.action_items_json,
        "started_at": row.started_at,
        "ended_at": row.ended_at,
    }


def _meeting_msg_dict(row: AgentMeetingMessage) -> dict[str, Any]:
    return {
        "id": row.id,
        "meeting_id": row.meeting_id,
        "speaker_slug": row.speaker_slug,
        "turn_index": int(row.turn_index),
        "message_md": row.message_md,
        "metadata_json": row.metadata_json,
        "created_at": row.created_at,
    }


def _memory_dict(row: AgentMemoryChunk) -> dict[str, Any]:
    return {
        "id": row.id,
        "memory_type": row.memory_type,
        "author_agent": row.author_agent,
        "domain": row.domain,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "content_text": row.content_text,
        "content_hash": row.content_hash,
        "embedding_blob": row.embedding_blob,
        "embedding_model": row.embedding_model,
        "importance": int(row.importance),
        "access_count": int(row.access_count),
        "last_accessed_at": row.last_accessed_at,
        "expires_at": row.expires_at,
        "created_at": row.created_at,
    }


class AgentRepository:
    """CRUD & query helpers for autonomous agents, shared context, meetings, usage, and RAG."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # --- Profiles ---

    async def list_profiles(self) -> list[dict[str, Any]]:
        rows = (
            await self._s.execute(
                select(AgentProfile).order_by(AgentProfile.is_orchestrator.desc(), AgentProfile.id.asc())
            )
        ).scalars().all()
        return [_profile_dict(r) for r in rows]

    async def get_profile(self, slug: str) -> dict[str, Any] | None:
        row = (
            await self._s.execute(select(AgentProfile).where(AgentProfile.slug == slug))
        ).scalar_one_or_none()
        return _profile_dict(row) if row is not None else None

    async def upsert_profile(
        self,
        *,
        slug: str,
        name: str,
        role_title: str,
        department: str,
        is_orchestrator: bool,
        soul_md: str,
        instructions_md: str,
        daily_token_cap: int = 100_000,
    ) -> dict[str, Any]:
        existing = (
            await self._s.execute(select(AgentProfile).where(AgentProfile.slug == slug))
        ).scalar_one_or_none()
        if existing is None:
            row = AgentProfile(
                slug=slug,
                name=name,
                role_title=role_title,
                department=department,
                is_orchestrator=is_orchestrator,
                soul_md=soul_md,
                instructions_md=instructions_md,
                daily_token_cap=daily_token_cap,
            )
            self._s.add(row)
            await self._s.flush()
            return _profile_dict(row)
        return _profile_dict(existing)

    async def update_profile(
        self,
        slug: str,
        *,
        soul_md: str | None = None,
        instructions_md: str | None = None,
        enabled: bool | None = None,
        model_override: str | None = None,
        clear_model_override: bool = False,
        daily_token_cap: int | None = None,
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {"updated_at": utcnow()}
        if soul_md is not None:
            values["soul_md"] = soul_md
        if instructions_md is not None:
            values["instructions_md"] = instructions_md
        if enabled is not None:
            values["enabled"] = enabled
        if clear_model_override:
            values["model_override"] = None
        elif model_override is not None:
            values["model_override"] = model_override
        if daily_token_cap is not None:
            values["daily_token_cap"] = daily_token_cap
        await self._s.execute(update(AgentProfile).where(AgentProfile.slug == slug).values(**values))
        return await self.get_profile(slug)

    async def set_status(
        self,
        slug: str,
        *,
        status: str,
        current_task_id: int | None = None,
        current_activity: str | None = None,
    ) -> None:
        await self._s.execute(
            update(AgentProfile)
            .where(AgentProfile.slug == slug)
            .values(
                status=status,
                current_task_id=current_task_id,
                current_activity=current_activity,
                last_heartbeat_at=utcnow(),
                updated_at=utcnow(),
            )
        )

    # --- Tasks ---

    async def create_task(
        self,
        *,
        assigned_agent_slug: str,
        created_by_slug: str,
        title: str,
        objective: str,
        input_json: str = "{}",
        priority: int = 50,
        parent_task_id: int | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        row = AgentTask(
            parent_task_id=parent_task_id,
            assigned_agent_slug=assigned_agent_slug,
            created_by_slug=created_by_slug,
            title=title[:200],
            objective=objective,
            input_json=input_json,
            priority=priority,
            status="queued",
            correlation_id=correlation_id,
        )
        self._s.add(row)
        await self._s.flush()
        return _task_dict(row)

    async def get_task(self, task_id: int) -> dict[str, Any] | None:
        row = (await self._s.execute(select(AgentTask).where(AgentTask.id == task_id))).scalar_one_or_none()
        return _task_dict(row) if row is not None else None

    async def list_tasks(
        self,
        *,
        agent_slug: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        stmt = select(AgentTask).order_by(AgentTask.id.desc()).limit(limit)
        if agent_slug:
            stmt = stmt.where(AgentTask.assigned_agent_slug == agent_slug)
        if status:
            stmt = stmt.where(AgentTask.status == status)
        rows = (await self._s.execute(stmt)).scalars().all()
        return [_task_dict(r) for r in rows]

    async def update_task_status(
        self,
        task_id: int,
        *,
        status: str,
        output_json: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {"status": status}
        now = utcnow()
        if status == "queued":
            values["started_at"] = None
            values["completed_at"] = None
        elif status == "running":
            values["started_at"] = now
            values["completed_at"] = None
            if error_message is None:
                values["error_message"] = None
        elif status in {"completed", "failed", "waiting_human"}:
            values["completed_at"] = now
            if status == "completed" and error_message is None:
                values["error_message"] = None
        if output_json is not None:
            values["output_json"] = output_json
        if error_message is not None:
            values["error_message"] = error_message
        await self._s.execute(update(AgentTask).where(AgentTask.id == task_id).values(**values))
        return await self.get_task(task_id)

    async def acknowledge_failed_tasks(
        self,
        *,
        task_ids: list[int] | None = None,
        new_status: str = "resolved_failed",
    ) -> list[int]:
        """Mark historical failed AgentTask rows as resolved_failed so active error counts clear."""
        stmt = select(AgentTask.id).where(AgentTask.status == "failed")
        if task_ids is not None:
            if not task_ids:
                return []
            stmt = stmt.where(AgentTask.id.in_(task_ids))
        matched_ids = [int(r) for r in (await self._s.execute(stmt)).scalars().all()]
        if not matched_ids:
            return []
        await self._s.execute(
            update(AgentTask)
            .where(AgentTask.id.in_(matched_ids), AgentTask.status == "failed")
            .values(status=new_status, completed_at=utcnow())
        )
        return matched_ids

    # --- Shared Context ---

    async def add_context_entry(
        self,
        *,
        author_agent_slug: str,
        category: str,
        summary_text: str,
        payload_json: str = "{}",
        importance: int = 5,
        entity_type: str | None = None,
        entity_id: int | None = None,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        row = SharedContextEntry(
            author_agent_slug=author_agent_slug,
            category=category,
            entity_type=entity_type,
            entity_id=entity_id,
            summary_text=summary_text,
            payload_json=payload_json,
            importance=max(1, min(10, importance)),
            expires_at=expires_at,
        )
        self._s.add(row)
        await self._s.flush()
        return _context_dict(row)

    async def list_context_entries(
        self,
        *,
        categories: list[str] | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        now = utcnow()
        stmt = (
            select(SharedContextEntry)
            .where((SharedContextEntry.expires_at.is_(None)) | (SharedContextEntry.expires_at > now))
            .order_by(SharedContextEntry.importance.desc(), SharedContextEntry.id.desc())
            .limit(limit)
        )
        if categories:
            stmt = stmt.where(SharedContextEntry.category.in_(categories))
        rows = (await self._s.execute(stmt)).scalars().all()
        return [_context_dict(r) for r in rows]

    # --- Meetings ---

    async def create_meeting(
        self,
        *,
        topic: str,
        called_by_slug: str,
        participants_json: str,
    ) -> dict[str, Any]:
        row = AgentMeeting(
            topic=topic[:255],
            called_by_slug=called_by_slug,
            status="active",
            participants_json=participants_json,
        )
        self._s.add(row)
        await self._s.flush()
        return _meeting_dict(row)

    async def add_meeting_message(
        self,
        *,
        meeting_id: int,
        speaker_slug: str,
        turn_index: int,
        message_md: str,
        metadata_json: str = "{}",
    ) -> dict[str, Any]:
        row = AgentMeetingMessage(
            meeting_id=meeting_id,
            speaker_slug=speaker_slug,
            turn_index=turn_index,
            message_md=message_md,
            metadata_json=metadata_json,
        )
        self._s.add(row)
        await self._s.flush()
        return _meeting_msg_dict(row)

    async def finish_meeting(
        self,
        meeting_id: int,
        *,
        status: str = "completed",
        summary_md: str | None = None,
        action_items_json: str = "[]",
    ) -> dict[str, Any] | None:
        await self._s.execute(
            update(AgentMeeting)
            .where(AgentMeeting.id == meeting_id)
            .values(
                status=status,
                summary_md=summary_md,
                action_items_json=action_items_json,
                ended_at=utcnow(),
            )
        )
        return await self.get_meeting(meeting_id)

    async def get_meeting(self, meeting_id: int) -> dict[str, Any] | None:
        row = (
            await self._s.execute(select(AgentMeeting).where(AgentMeeting.id == meeting_id))
        ).scalar_one_or_none()
        if row is None:
            return None
        msgs = (
            await self._s.execute(
                select(AgentMeetingMessage)
                .where(AgentMeetingMessage.meeting_id == meeting_id)
                .order_by(AgentMeetingMessage.turn_index.asc(), AgentMeetingMessage.id.asc())
            )
        ).scalars().all()
        out = _meeting_dict(row)
        out["messages"] = [_meeting_msg_dict(m) for m in msgs]
        return out

    async def list_meetings(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = (
            await self._s.execute(select(AgentMeeting).order_by(AgentMeeting.id.desc()).limit(limit))
        ).scalars().all()
        return [_meeting_dict(r) for r in rows]

    # --- LLM Usage Ledger ---

    async def record_llm_usage(
        self,
        *,
        agent_slug: str,
        model: str,
        input_tokens: int,
        cached_tokens: int,
        output_tokens: int,
        est_cost_usd: float,
        task_id: int | None = None,
    ) -> None:
        self._s.add(
            LlmUsageLedger(
                agent_slug=agent_slug,
                model=model,
                input_tokens=max(0, input_tokens),
                cached_tokens=max(0, cached_tokens),
                output_tokens=max(0, output_tokens),
                est_cost_usd=max(0.0, est_cost_usd),
                task_id=task_id,
            )
        )
        await self._s.flush()

    async def get_daily_usage_summary(self, *, agent_slug: str | None = None) -> dict[str, Any]:
        since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        stmt = select(
            func.coalesce(func.sum(LlmUsageLedger.input_tokens), 0),
            func.coalesce(func.sum(LlmUsageLedger.cached_tokens), 0),
            func.coalesce(func.sum(LlmUsageLedger.output_tokens), 0),
            func.coalesce(func.sum(LlmUsageLedger.est_cost_usd), 0.0),
            func.count(LlmUsageLedger.id),
        ).where(LlmUsageLedger.created_at >= since)
        if agent_slug:
            stmt = stmt.where(LlmUsageLedger.agent_slug == agent_slug)
        row = (await self._s.execute(stmt)).one()
        in_tok, cached_tok, out_tok, cost, calls = row
        return {
            "input_tokens": int(in_tok or 0),
            "cached_tokens": int(cached_tok or 0),
            "output_tokens": int(out_tok or 0),
            "total_tokens": int((in_tok or 0) + (out_tok or 0)),
            "est_cost_usd": float(cost or 0.0),
            "calls": int(calls or 0),
        }

    async def get_daily_usage_by_agent(self) -> list[dict[str, Any]]:
        since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        rows = (
            await self._s.execute(
                select(
                    LlmUsageLedger.agent_slug,
                    func.coalesce(func.sum(LlmUsageLedger.input_tokens), 0),
                    func.coalesce(func.sum(LlmUsageLedger.cached_tokens), 0),
                    func.coalesce(func.sum(LlmUsageLedger.output_tokens), 0),
                    func.coalesce(func.sum(LlmUsageLedger.est_cost_usd), 0.0),
                    func.count(LlmUsageLedger.id),
                )
                .where(LlmUsageLedger.created_at >= since)
                .group_by(LlmUsageLedger.agent_slug)
            )
        ).all()
        return [
            {
                "agent_slug": r[0],
                "input_tokens": int(r[1] or 0),
                "cached_tokens": int(r[2] or 0),
                "output_tokens": int(r[3] or 0),
                "total_tokens": int((r[1] or 0) + (r[3] or 0)),
                "est_cost_usd": float(r[4] or 0.0),
                "calls": int(r[5] or 0),
            }
            for r in rows
        ]

    # --- RAG Memory Chunks ---

    async def get_memory_by_hash(self, content_hash: str) -> dict[str, Any] | None:
        row = (
            await self._s.execute(
                select(AgentMemoryChunk).where(AgentMemoryChunk.content_hash == content_hash)
            )
        ).scalar_one_or_none()
        return _memory_dict(row) if row is not None else None

    async def insert_memory_chunk(
        self,
        *,
        memory_type: str,
        author_agent: str,
        domain: str | None,
        entity_type: str | None,
        entity_id: int | None,
        content_text: str,
        content_hash: str,
        embedding_blob: bytes | None,
        embedding_model: str | None,
        importance: int,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        row = AgentMemoryChunk(
            memory_type=memory_type,
            author_agent=author_agent,
            domain=domain,
            entity_type=entity_type,
            entity_id=entity_id,
            content_text=content_text,
            content_hash=content_hash,
            embedding_blob=embedding_blob,
            embedding_model=embedding_model,
            importance=max(1, min(10, importance)),
            expires_at=expires_at,
        )
        self._s.add(row)
        await self._s.flush()
        return _memory_dict(row)

    async def bump_memory_importance(self, memory_id: int, importance: int) -> None:
        await self._s.execute(
            update(AgentMemoryChunk)
            .where(AgentMemoryChunk.id == memory_id)
            .values(importance=max(1, min(10, importance)), last_accessed_at=utcnow())
        )

    async def record_memory_access(self, memory_ids: list[int]) -> None:
        if not memory_ids:
            return
        await self._s.execute(
            update(AgentMemoryChunk)
            .where(AgentMemoryChunk.id.in_(memory_ids))
            .values(
                access_count=AgentMemoryChunk.access_count + 1,
                last_accessed_at=utcnow(),
            )
        )

    async def list_memory_candidates(
        self,
        *,
        domain: str | None = None,
        memory_types: list[str] | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        now = utcnow()
        stmt = (
            select(AgentMemoryChunk)
            .where((AgentMemoryChunk.expires_at.is_(None)) | (AgentMemoryChunk.expires_at > now))
            .order_by(AgentMemoryChunk.importance.desc(), AgentMemoryChunk.id.desc())
            .limit(limit)
        )
        if domain:
            stmt = stmt.where((AgentMemoryChunk.domain == domain) | (AgentMemoryChunk.domain.is_(None)))
        if memory_types:
            stmt = stmt.where(AgentMemoryChunk.memory_type.in_(memory_types))
        rows = (await self._s.execute(stmt)).scalars().all()
        return [_memory_dict(r) for r in rows]

    async def fts5_search_ids(
        self,
        fts_query: str,
        *,
        limit: int = 40,
    ) -> list[int]:
        if not fts_query.strip():
            return []
        bind = self._s.get_bind()
        if bind is None or bind.dialect.name != "sqlite":
            return []
        rows = (
            await self._s.execute(
                text(
                    "SELECT rowid FROM agent_memory_fts WHERE agent_memory_fts MATCH :q ORDER BY bm25(agent_memory_fts) LIMIT :lim"
                ),
                {"q": fts_query, "lim": limit},
            )
        ).all()
        return [int(r[0]) for r in rows]

    async def delete_memory_chunk(self, memory_id: int) -> bool:
        res = await self._s.execute(delete(AgentMemoryChunk).where(AgentMemoryChunk.id == memory_id))
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def prune_expired_memories(self, *, max_per_domain: int = 25) -> int:
        now = utcnow()
        res = await self._s.execute(
            delete(AgentMemoryChunk).where(
                AgentMemoryChunk.expires_at.is_not(None),
                AgentMemoryChunk.expires_at < now,
            )
        )
        deleted = int(getattr(res, "rowcount", 0) or 0)
        # Cap non-pinned rows per domain
        domains = (
            await self._s.execute(
                select(AgentMemoryChunk.domain).where(AgentMemoryChunk.domain.is_not(None)).distinct()
            )
        ).scalars().all()
        for dom in domains:
            rows = (
                await self._s.execute(
                    select(AgentMemoryChunk.id)
                    .where(AgentMemoryChunk.domain == dom, AgentMemoryChunk.importance < 10)
                    .order_by(AgentMemoryChunk.importance.desc(), AgentMemoryChunk.id.desc())
                    .offset(max_per_domain)
                )
            ).scalars().all()
            if rows:
                d_res = await self._s.execute(
                    delete(AgentMemoryChunk).where(AgentMemoryChunk.id.in_(list(rows)))
                )
                deleted += int(getattr(d_res, "rowcount", 0) or 0)
        return deleted

    # --- Closed-Loop Agent Task Cycles ---

    async def create_cycle(
        self,
        *,
        task_id: int | None,
        parent_cycle_id: int | None = None,
        agent_slug: str,
        channel: str,
        entity_type: str,
        entity_id: str,
        iteration: int = 1,
        max_iterations: int = 2,
        assigned_task_json: str = "{}",
        aimed_result_json: str = "{}",
        baseline_snapshot_json: str = "{}",
        reevaluation_phase: str = "immediate",
        reevaluation_due_at: datetime | None = None,
    ) -> dict[str, Any]:
        row = AgentTaskCycle(
            task_id=task_id,
            parent_cycle_id=parent_cycle_id,
            agent_slug=agent_slug,
            channel=channel,
            entity_type=entity_type,
            entity_id=str(entity_id)[:128],
            iteration=max(1, iteration),
            max_iterations=max(1, min(max_iterations, 2)),
            assigned_task_json=assigned_task_json,
            aimed_result_json=aimed_result_json,
            baseline_snapshot_json=baseline_snapshot_json,
            reevaluation_verdict="pending",
            reevaluation_phase=reevaluation_phase,
            reevaluation_due_at=reevaluation_due_at,
        )
        self._s.add(row)
        await self._s.flush()
        return _cycle_dict(row)

    async def get_cycle(self, cycle_id: int) -> dict[str, Any] | None:
        row = (
            await self._s.execute(select(AgentTaskCycle).where(AgentTaskCycle.id == cycle_id))
        ).scalar_one_or_none()
        return _cycle_dict(row) if row is not None else None

    async def get_cycle_by_task(self, task_id: int) -> dict[str, Any] | None:
        row = (
            await self._s.execute(
                select(AgentTaskCycle)
                .where(AgentTaskCycle.task_id == task_id)
                .order_by(AgentTaskCycle.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return _cycle_dict(row) if row is not None else None

    async def list_cycles(
        self,
        *,
        agent_slug: str | None = None,
        channel: str | None = None,
        verdict: str | None = None,
        entity_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        stmt = select(AgentTaskCycle).order_by(AgentTaskCycle.id.desc()).limit(limit)
        if agent_slug:
            stmt = stmt.where(AgentTaskCycle.agent_slug == agent_slug)
        if channel:
            stmt = stmt.where(AgentTaskCycle.channel == channel)
        if verdict:
            stmt = stmt.where(AgentTaskCycle.reevaluation_verdict == verdict)
        if entity_id:
            stmt = stmt.where(AgentTaskCycle.entity_id == str(entity_id))
        rows = (await self._s.execute(stmt)).scalars().all()
        return [_cycle_dict(r) for r in rows]

    async def has_active_onpage_cycle(
        self,
        entity_id: str,
        *,
        exclude_cycle_id: int | None = None,
    ) -> bool:
        """Return True if an unclosed onpage_seo cycle is active on this tool_slug/URL."""
        stmt = select(AgentTaskCycle.id).where(
            AgentTaskCycle.channel == "onpage_seo",
            AgentTaskCycle.entity_id == str(entity_id),
            AgentTaskCycle.reevaluation_phase != "closed",
            AgentTaskCycle.reevaluation_verdict.in_(["pending", "iterate"]),
        )
        if exclude_cycle_id is not None:
            stmt = stmt.where(AgentTaskCycle.id != exclude_cycle_id)
        row = (await self._s.execute(stmt.limit(1))).scalar_one_or_none()
        return row is not None

    async def has_recent_rollback_cooldown(
        self,
        entity_id: str,
        *,
        agent_slug: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Return True if entity_id is inside a post-rollback cooldown window."""
        ref = now or utcnow()
        stmt = select(AgentTaskCycle.id).where(
            AgentTaskCycle.entity_id == str(entity_id),
            AgentTaskCycle.reevaluation_verdict == "rollback",
            AgentTaskCycle.cooldown_until.is_not(None),
            AgentTaskCycle.cooldown_until > ref,
        )
        if agent_slug:
            stmt = stmt.where(AgentTaskCycle.agent_slug == agent_slug)
        row = (await self._s.execute(stmt.limit(1))).scalar_one_or_none()
        return row is not None

    async def list_due_cycles(
        self, *, now: datetime | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        ref = now or utcnow()
        stmt = (
            select(AgentTaskCycle)
            .where(
                AgentTaskCycle.reevaluation_verdict == "pending",
                AgentTaskCycle.reevaluation_phase != "closed",
                AgentTaskCycle.reevaluation_due_at.is_not(None),
                AgentTaskCycle.reevaluation_due_at <= ref,
            )
            .order_by(AgentTaskCycle.reevaluation_due_at.asc(), AgentTaskCycle.id.asc())
            .limit(limit)
        )
        rows = (await self._s.execute(stmt)).scalars().all()
        return [_cycle_dict(r) for r in rows]

    async def update_cycle_gained(
        self,
        cycle_id: int,
        *,
        gained_result_json: str,
        drawback_json: str | None = None,
        reevaluation_phase: str | None = None,
        reevaluation_due_at: datetime | None = None,
        reevaluation_verdict: str | None = None,
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {
            "gained_result_json": gained_result_json,
            "updated_at": utcnow(),
        }
        if drawback_json is not None:
            values["drawback_json"] = drawback_json
        if reevaluation_phase is not None:
            values["reevaluation_phase"] = reevaluation_phase
        if reevaluation_due_at is not None:
            values["reevaluation_due_at"] = reevaluation_due_at
        if reevaluation_verdict is not None:
            values["reevaluation_verdict"] = reevaluation_verdict
        await self._s.execute(
            update(AgentTaskCycle).where(AgentTaskCycle.id == cycle_id).values(**values)
        )
        return await self.get_cycle(cycle_id)

    async def finalize_cycle_verdict(
        self,
        cycle_id: int,
        *,
        verdict: str,
        phase: str,
        drawback_json: str,
        gained_result_json: str | None = None,
        next_due_at: datetime | None = None,
        cooldown_until: datetime | None = None,
    ) -> dict[str, Any] | None:
        now = utcnow()
        values: dict[str, Any] = {
            "reevaluation_verdict": verdict,
            "reevaluation_phase": phase,
            "drawback_json": drawback_json,
            "reevaluation_due_at": next_due_at,
            "evaluated_at": now,
            "updated_at": now,
        }
        if gained_result_json is not None:
            values["gained_result_json"] = gained_result_json
        if cooldown_until is not None:
            values["cooldown_until"] = cooldown_until
        await self._s.execute(
            update(AgentTaskCycle).where(AgentTaskCycle.id == cycle_id).values(**values)
        )
        return await self.get_cycle(cycle_id)

    async def finalize_orphaned_cycles_for_failed_tasks(self) -> list[int]:
        """Close pending cycles linked to failed/resolved_failed tasks that lack gained output."""
        stmt = (
            select(AgentTaskCycle.id)
            .join(AgentTask, AgentTaskCycle.task_id == AgentTask.id)
            .where(
                AgentTaskCycle.reevaluation_verdict == "pending",
                AgentTaskCycle.reevaluation_phase != "closed",
                AgentTask.status.in_(["failed", "resolved_failed"]),
                (
                    AgentTaskCycle.gained_result_json.is_(None)
                    | AgentTaskCycle.gained_result_json.in_(["{}", ""])
                ),
            )
        )
        cycle_ids = [int(r) for r in (await self._s.execute(stmt)).scalars().all()]
        if not cycle_ids:
            return []
        now = utcnow()
        drawback = json.dumps(
            {"reason_code": "reconciled_failed_task", "blocking_factor": "agent_task_failed"}
        )
        await self._s.execute(
            update(AgentTaskCycle)
            .where(AgentTaskCycle.id.in_(cycle_ids))
            .values(
                reevaluation_verdict="discard_target",
                reevaluation_phase="closed",
                drawback_json=drawback,
                reevaluation_due_at=None,
                evaluated_at=now,
                updated_at=now,
            )
        )
        return cycle_ids

    async def get_cycle_scorecard_summary(self) -> dict[str, Any]:
        rows = (await self._s.execute(select(AgentTaskCycle).order_by(AgentTaskCycle.id.desc()).limit(500))).scalars().all()
        by_agent: dict[str, dict[str, Any]] = {}
        by_channel: dict[str, dict[str, int]] = {
            "onpage_seo": {"total": 0, "keep": 0, "iterate": 0, "rollback": 0, "pending": 0, "escalate_human_browser": 0, "discard_target": 0},
            "offpage_seo": {"total": 0, "keep": 0, "iterate": 0, "rollback": 0, "pending": 0, "escalate_human_browser": 0, "discard_target": 0},
        }
        for r in rows:
            a_stat = by_agent.setdefault(
                r.agent_slug,
                {
                    "agent_slug": r.agent_slug,
                    "total": 0,
                    "keep": 0,
                    "iterate": 0,
                    "rollback": 0,
                    "pending": 0,
                    "escalate_human_browser": 0,
                    "discard_target": 0,
                    "total_cost_usd": 0.0,
                },
            )
            a_stat["total"] += 1
            v = r.reevaluation_verdict
            if v in a_stat:
                a_stat[v] += 1
            ch_stat = by_channel.setdefault(
                r.channel,
                {"total": 0, "keep": 0, "iterate": 0, "rollback": 0, "pending": 0, "escalate_human_browser": 0, "discard_target": 0},
            )
            ch_stat["total"] += 1
            if v in ch_stat:
                ch_stat[v] += 1
        return {
            "total_cycles": len(rows),
            "by_agent": list(by_agent.values()),
            "by_channel": by_channel,
        }
