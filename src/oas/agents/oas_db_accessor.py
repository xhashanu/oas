"""Scoped local OAS SQLite DB accessor enforcing strict table/column allowlists for agents."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from oas.db.models import (
    AgentMemoryChunk,
    AgentTaskCycle,
    BacklinkAction,
    BugReport,
    Draft,
    GrowthGoal,
    Prospect,
    QueryItem,
    SeoAudit,
    TargetDomain,
)
from oas.db.uow import UoWFactory
from oas.domain.errors import PolicyDeniedError, ValidationError

_READABLE_TABLES: frozenset[str] = frozenset(
    {
        "target_domains",
        "prospects",
        "drafts",
        "backlink_actions",
        "seo_audits",
        "agent_task_cycles",
        "agent_memory_chunks",
        "growth_goals",
        "bug_reports",
        "query_queue",
    }
)

_MUTABLE_TABLES: frozenset[str] = frozenset(
    {
        "query_queue",
        "growth_goals",
        "bug_reports",
        "agent_memory_chunks",
    }
)

_HARD_DENIED_TABLES: frozenset[str] = frozenset(
    {
        "portal_credentials",
        "workspace_accounts",
        "system_config",
        "llm_usage_ledger",
        "backlink_browser_sessions",
    }
)

_SECRET_COLUMN_MARKERS = ("_enc", "password", "secret", "token")


def _strip_secrets(row: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in row.items()
        if not any(m in k.lower() for m in _SECRET_COLUMN_MARKERS) and k != "embedding_blob"
    }


def _model_to_safe_dict(obj: Any) -> dict[str, Any]:
    raw = {col.name: getattr(obj, col.name) for col in obj.__table__.columns}
    return _strip_secrets(raw)


class OasDbToolAccessor:
    """Strictly scoped typed read/write accessor to data/oas.db for autonomous agents."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def query(
        self,
        *,
        table: str,
        filters: dict[str, Any] | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        t = table.strip().lower()
        if t in _HARD_DENIED_TABLES or t not in _READABLE_TABLES:
            raise PolicyDeniedError(
                "DB_ACCESS_DENIED",
                f"Agent read access to table '{table}' is strictly denied by code guardrail.",
            )

        capped_limit = max(1, min(int(limit), 50))
        flt = filters or {}

        model_map: dict[str, Any] = {
            "target_domains": TargetDomain,
            "prospects": Prospect,
            "drafts": Draft,
            "backlink_actions": BacklinkAction,
            "seo_audits": SeoAudit,
            "agent_task_cycles": AgentTaskCycle,
            "agent_memory_chunks": AgentMemoryChunk,
            "growth_goals": GrowthGoal,
            "bug_reports": BugReport,
            "query_queue": QueryItem,
        }
        model_cls = model_map[t]
        stmt = select(model_cls).order_by(model_cls.id.desc()).limit(capped_limit)
        for k, v in flt.items():
            if any(m in str(k).lower() for m in _SECRET_COLUMN_MARKERS):
                raise PolicyDeniedError("DB_ACCESS_DENIED", f"Filtered column '{k}' is forbidden.")
            if hasattr(model_cls, k):
                stmt = stmt.where(getattr(model_cls, k) == v)

        async with self._uow_factory() as uow:
            rows = (await uow.session.execute(stmt)).scalars().all()
        return {"table": t, "count": len(rows), "items": [_model_to_safe_dict(r) for r in rows]}

    async def mutate(
        self,
        *,
        table: str,
        operation: str,
        payload: dict[str, Any],
        agent_slug: str,
    ) -> dict[str, Any]:
        t = table.strip().lower()
        if t in _HARD_DENIED_TABLES or t not in _MUTABLE_TABLES:
            raise PolicyDeniedError(
                "DB_MUTATE_DENIED",
                f"Direct agent mutation on '{table}' is forbidden; use dedicated services.",
            )

        op = operation.strip().lower()
        async with self._uow_factory() as uow:
            if t == "query_queue" and op == "create":
                q_text = str(payload.get("query_text") or "").strip()
                if not q_text:
                    raise ValidationError("query_text is required")
                row = await uow.queries.create(
                    query_text=q_text[:300],
                    category=str(payload.get("category") or "discovery")[:60],
                    priority=max(1, min(100, int(payload.get("priority") or 50))),
                )
                await uow.commit()
                return {"table": t, "operation": op, "item": row}

            if t == "bug_reports" and op == "create":
                title = str(payload.get("title") or "").strip()
                desc = str(payload.get("description") or "").strip()
                if not title or not desc:
                    raise ValidationError("title and description are required")
                row = await uow.bugs.create(
                    BugReport(
                        title=title[:255],
                        description=desc[:4000],
                        source=str(payload.get("source") or "seo_audit")[:30],
                        severity=str(payload.get("severity") or "medium")[:20],
                        affected_url=str(payload.get("affected_url") or "")[:500] or None,
                        created_by=f"agent:{agent_slug}",
                    )
                )
                await uow.commit()
                return {"table": t, "operation": op, "item": row}

            if t == "growth_goals" and op == "update_progress":
                gid = int(payload["goal_id"])
                val = float(payload["current_value"])
                updated = await uow.goals.update_fields(gid, current_value=val)
                await uow.commit()
                return {"table": t, "operation": op, "item": updated}

            if t == "agent_memory_chunks" and op == "delete":
                mid = int(payload["memory_id"])
                deleted = await uow.agents.delete_memory_chunk(mid)
                await uow.commit()
                return {"table": t, "operation": op, "deleted": deleted, "memory_id": mid}

        raise ValidationError(
            f"Unsupported operation '{op}' on table '{t}' (payload={json.dumps(payload)[:120]})"
        )
