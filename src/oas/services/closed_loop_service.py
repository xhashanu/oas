"""Grounded closed-loop state machine (Assigned -> Aimed -> Gained -> Drawback -> Re-Evaluation)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Protocol

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.errors import ConflictError, NotFoundError
from oas.observability import get_logger
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_DEFAULT_ROLLBACK_COOLDOWN_DAYS = 30
_MIN_GSC_BASELINE_CLICKS = 25
_MIN_GSC_BASELINE_IMPRESSIONS = 500
_RELATIVE_REGRESSION_THRESHOLD = -0.15


class _DbBridgeProto(Protocol):
    @property
    def is_configured(self) -> bool: ...
    async def get_tool(self, identifier: str, *, language: str = "english") -> dict[str, Any]: ...
    async def rollback_tool_seo(
        self,
        slug: str,
        *,
        revision_id: int | None = None,
        expected_revision_id: int | None = None,
        reason: str = "closed_loop_regression",
    ) -> dict[str, Any]: ...


class _FunnelCheckerProto(Protocol):
    async def verify_live_backlink_dom(
        self, action_id: int, *, expected_target_domain: str | None = None
    ) -> dict[str, Any]: ...
    async def verify_onpage_live_dom(
        self,
        page_url: str,
        *,
        expected_title: str | None = None,
        expected_h1: str | None = None,
        expect_indexable: bool | None = None,
    ) -> dict[str, Any]: ...


def _safe_json_loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except ValueError:
        return {}


class ClosedLoopService:
    """Manages grounded closed-loop agent cycles with noise-resistant auto-rollback."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        memory_rag: MemoryRagService | None = None,
        shared_context: SharedContextService | None = None,
        toolbox24_db: _DbBridgeProto | None = None,
        funnel_checker: _FunnelCheckerProto | None = None,
        site_base_url: str = "https://www.toolbox24.org",
    ) -> None:
        self._uow_factory = uow_factory
        self._memory_rag = memory_rag
        self._shared_context = shared_context
        self._tb24_db = toolbox24_db
        self._funnel_checker = funnel_checker
        self._site_base_url = site_base_url.rstrip("/")

    def set_toolbox24_db(self, client: _DbBridgeProto | None) -> None:
        self._tb24_db = client

    def set_funnel_checker(self, checker: _FunnelCheckerProto | None) -> None:
        self._funnel_checker = checker

    def _resolve_tool_url(self, entity_id: str, page_url: str | None = None) -> str:
        if page_url and page_url.startswith(("http://", "https://")):
            return page_url
        clean = entity_id.strip().lstrip("/")
        if clean == "home":
            return f"{self._site_base_url}/"
        return f"{self._site_base_url}/{clean}"

    async def capture_onpage_baseline(
        self,
        *,
        tool_slug: str,
        page_url: str | None = None,
    ) -> dict[str, Any]:
        """Capture deterministic pre-execution DB + 14d GSC + site-wide GSC + audit baseline."""
        eff_url = self._resolve_tool_url(tool_slug, page_url)
        baseline: dict[str, Any] = {
            "tool_slug": tool_slug,
            "page_url": eff_url,
            "captured_at": utcnow().isoformat(),
        }

        if self._tb24_db is not None and self._tb24_db.is_configured and tool_slug != "home":
            try:
                tool_data = await self._tb24_db.get_tool(tool_slug)
                payload = tool_data.get("data", tool_data)
                if isinstance(payload, dict):
                    baseline["db_snapshot"] = {
                        "revision_id": payload.get("latest_revision_id"),
                        "is_indexable": payload.get("is_indexable"),
                        "meta_title": (payload.get("seo") or {}).get("meta_title"),
                        "h1_title": (payload.get("seo") or {}).get("h1_title"),
                        "meta_description": (payload.get("seo") or {}).get("meta_description"),
                    }
            except Exception as exc:
                baseline["db_snapshot_error"] = str(exc)[:180]

        async with self._uow_factory() as uow:
            max_gsc = await uow.analytics.get_max_gsc_date()
            if max_gsc is not None:
                start_d = max_gsc - timedelta(days=13)
                page_win = await uow.analytics.get_page_window_metrics(
                    page_url=eff_url, start_date=start_d, end_date=max_gsc
                )
                site_win = await uow.analytics.aggregate_window(days=14)
                baseline["gsc_window_end"] = max_gsc.isoformat()
                baseline["gsc_14d"] = page_win
                baseline["site_gsc_14d"] = site_win.get("gsc") or {}
            latest_audit = await uow.seo_audits.get_latest_for_url(eff_url)
            if latest_audit is not None:
                baseline["seo_audit"] = {
                    "audit_id": latest_audit["id"],
                    "overall_score": latest_audit["overall_score"],
                    "onpage_score": latest_audit["onpage_score"],
                    "schema_score": latest_audit["schema_score"],
                    "geo_score": latest_audit["geo_score"],
                }
        return baseline

    async def capture_offpage_baseline(
        self,
        *,
        entity_type: str,
        entity_id: str,
    ) -> dict[str, Any]:
        """Capture deterministic pre-execution Off-Page ground truth."""
        baseline: dict[str, Any] = {
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "captured_at": utcnow().isoformat(),
        }
        async with self._uow_factory() as uow:
            if entity_type == "backlink_action" and str(entity_id).isdigit():
                act = await uow.backlinks.get_by_id(int(entity_id))
                if act is not None:
                    baseline["action_status"] = act.get("status")
                    baseline["funnel"] = act.get("funnel")
                    baseline["target_domain"] = act.get("target_domain")
                    baseline["funnel_check_status"] = act.get("funnel_check_status")
            elif entity_type == "prospect" and str(entity_id).isdigit():
                pros = await uow.prospects.get_by_id(int(entity_id))
                if pros is not None:
                    baseline["prospect_status"] = pros.get("status")
                    baseline["domain"] = pros.get("domain")
                    baseline["email_verification_status"] = pros.get("email_verification_status")
            actions, _ = await uow.backlinks.list_filtered(limit=250)
            baseline["site_verified_live_links"] = sum(
                1 for a in actions if a.get("funnel_check_status") == "verified_live"
            )
        return baseline

    async def start_cycle(
        self,
        *,
        task_id: int | None,
        agent_slug: str,
        channel: str,
        entity_type: str,
        entity_id: str,
        assigned_task: dict[str, Any],
        aimed_result: dict[str, Any],
        page_url: str | None = None,
        iteration: int = 1,
        parent_cycle_id: int | None = None,
        enforce_onpage_lock: bool = True,
    ) -> dict[str, Any]:
        """Capture pre-execution baseline and open a tracked AgentTaskCycle."""
        clean_entity = str(entity_id).strip()
        if task_id is not None:
            async with self._uow_factory() as uow:
                existing_for_task = await uow.agents.get_cycle_by_task(task_id)
            if existing_for_task is not None and existing_for_task.get("reevaluation_phase") != "closed":
                return existing_for_task

        if channel == "onpage_seo" and enforce_onpage_lock:
            async with self._uow_factory() as uow:
                if await uow.agents.has_active_onpage_cycle(clean_entity):
                    raise ConflictError(
                        f"Active onpage_seo cycle already exists for '{clean_entity}'"
                    )
                if await uow.agents.has_recent_rollback_cooldown(clean_entity, agent_slug=agent_slug):
                    raise ConflictError(
                        f"Entity '{clean_entity}' is in 30-day post-rollback cooldown for '{agent_slug}'"
                    )

        if channel == "onpage_seo":
            baseline = await self.capture_onpage_baseline(
                tool_slug=clean_entity, page_url=page_url
            )
        else:
            baseline = await self.capture_offpage_baseline(
                entity_type=entity_type, entity_id=clean_entity
            )

        async with self._uow_factory() as uow:
            cycle = await uow.agents.create_cycle(
                task_id=task_id,
                parent_cycle_id=parent_cycle_id,
                agent_slug=agent_slug,
                channel=channel,
                entity_type=entity_type,
                entity_id=clean_entity,
                iteration=iteration,
                max_iterations=2,
                assigned_task_json=json.dumps(assigned_task, default=str, ensure_ascii=False),
                aimed_result_json=json.dumps(aimed_result, default=str, ensure_ascii=False),
                baseline_snapshot_json=json.dumps(baseline, default=str, ensure_ascii=False),
                reevaluation_phase="immediate",
                reevaluation_due_at=utcnow() + timedelta(minutes=15),
            )
            await uow.commit()
        return cycle

    async def record_gained_result(
        self,
        cycle_id: int,
        *,
        gained_result: dict[str, Any],
        drawback: dict[str, Any] | None = None,
        needs_human_browser: bool = False,
        immediate_failure: bool = False,
        delayed_days: int | None = None,
    ) -> dict[str, Any]:
        """Persist execution outcome and schedule the next deterministic re-evaluation gate."""
        now = utcnow()
        async with self._uow_factory() as uow:
            cycle = await uow.agents.get_cycle(cycle_id)
            if cycle is None:
                raise NotFoundError(f"AgentTaskCycle #{cycle_id} not found")

            if needs_human_browser:
                updated = await uow.agents.update_cycle_gained(
                    cycle_id,
                    gained_result_json=json.dumps(gained_result, default=str, ensure_ascii=False),
                    drawback_json=json.dumps(
                        drawback or {"reason_code": "human_browser_verification", "blocking_factor": "browser_gate"},
                        default=str,
                    ),
                    reevaluation_phase="paused_human",
                    reevaluation_due_at=None,
                    reevaluation_verdict="escalate_human_browser",
                )
            elif immediate_failure:
                updated = await uow.agents.update_cycle_gained(
                    cycle_id,
                    gained_result_json=json.dumps(gained_result, default=str, ensure_ascii=False),
                    drawback_json=json.dumps(
                        drawback or {"reason_code": "immediate_failure", "regression_detected": True},
                        default=str,
                    ),
                    reevaluation_phase="immediate",
                    reevaluation_due_at=now,
                    reevaluation_verdict="pending",
                )
            else:
                if delayed_days is not None:
                    phase = f"d{delayed_days}"
                    due = now + timedelta(days=delayed_days)
                elif cycle["channel"] == "onpage_seo":
                    phase = "immediate"
                    due = now + timedelta(minutes=15)
                else:
                    phase = "d3"
                    due = now + timedelta(days=3)

                updated = await uow.agents.update_cycle_gained(
                    cycle_id,
                    gained_result_json=json.dumps(gained_result, default=str, ensure_ascii=False),
                    drawback_json=json.dumps(drawback or {}, default=str, ensure_ascii=False),
                    reevaluation_phase=phase,
                    reevaluation_due_at=due,
                    reevaluation_verdict="pending",
                )
            await uow.commit()
        return updated or cycle

    async def _execute_tool_rollback(
        self,
        cycle: dict[str, Any],
        *,
        reason: str,
    ) -> dict[str, Any]:
        gained = _safe_json_loads(cycle.get("gained_result_json"))
        baseline = _safe_json_loads(cycle.get("baseline_snapshot_json"))
        slug = str(cycle["entity_id"])
        rev_id = gained.get("revision_id")
        expected_rev_id = gained.get("new_revision_id") or rev_id

        if self._tb24_db is None or not self._tb24_db.is_configured or slug == "home":
            return {"status": "skipped_unconfigured", "tool_slug": slug, "revision_id": rev_id}

        try:
            res = await self._tb24_db.rollback_tool_seo(
                slug,
                revision_id=int(rev_id) if rev_id is not None else None,
                expected_revision_id=int(expected_rev_id) if expected_rev_id is not None else None,
                reason=reason,
            )
            return {"status": "rolled_back", "result": res, "baseline_meta": baseline.get("db_snapshot")}
        except Exception as exc:
            logger.warning("closed_loop_rollback_failed", cycle_id=cycle["id"], slug=slug, error=str(exc))
            return {"status": "rollback_error", "error": str(exc)[:240]}

    async def _enqueue_iteration(
        self,
        cycle: dict[str, Any],
        *,
        drawback: dict[str, Any],
    ) -> dict[str, Any] | None:
        assigned = _safe_json_loads(cycle.get("assigned_task_json"))
        next_iter = int(cycle["iteration"]) + 1
        agent_slug = str(cycle["agent_slug"])
        title = str(assigned.get("title") or f"Iterate {cycle['entity_type']} {cycle['entity_id']}")
        objective = (
            f"Iteration {next_iter}/2 after drawback ({drawback.get('reason_code', 'missed_target')}): "
            f"{assigned.get('objective') or title}"
        )
        input_payload = {
            **assigned,
            "iteration": next_iter,
            "parent_cycle_id": int(cycle["id"]),
            "prior_drawback": drawback,
        }
        async with self._uow_factory() as uow:
            task = await uow.agents.create_task(
                parent_task_id=cycle.get("task_id"),
                assigned_agent_slug=agent_slug,
                created_by_slug="atlas",
                title=f"[Iter {next_iter}] {title}"[:200],
                objective=objective[:1500],
                input_json=json.dumps(input_payload, default=str, ensure_ascii=False),
                priority=75,
                correlation_id=f"cycle-iter-{cycle['id']}-{next_iter}",
            )
            await uow.jobs.enqueue(
                job_type="agent_task_execute",
                payload_json=json.dumps({"task_id": task["id"]}),
                idempotency_key=f"agent-task-{task['id']}",
                priority=75,
            )
            await uow.commit()
        return task

    async def _ingest_lesson(
        self,
        *,
        memory_type: str,
        agent_slug: str,
        domain: str | None,
        entity_type: str,
        entity_id: int | None,
        content_text: str,
        importance: int = 8,
    ) -> None:
        if self._memory_rag is None:
            return
        try:
            await self._memory_rag.ingest(
                memory_type=memory_type,
                author_agent=agent_slug,
                domain=domain,
                entity_type=entity_type,
                entity_id=entity_id,
                content_text=content_text,
                importance=importance,
                ttl_days=90,
            )
        except Exception as exc:
            logger.debug("closed_loop_rag_ingest_skipped", error=str(exc))

    async def _evaluate_onpage_cycle(
        self,
        cycle: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        baseline = _safe_json_loads(cycle.get("baseline_snapshot_json"))
        gained = _safe_json_loads(cycle.get("gained_result_json"))
        aimed = _safe_json_loads(cycle.get("aimed_result_json"))
        drawback = _safe_json_loads(cycle.get("drawback_json"))
        slug = str(cycle["entity_id"])
        phase = str(cycle.get("reevaluation_phase") or "immediate")
        page_url = self._resolve_tool_url(slug, str(baseline.get("page_url") or "") or None)

        # 1) Immediate DOM/HTTP safety check (0-token Sentinel verification)
        if phase == "immediate":
            dom_failed = bool(
                gained.get("immediate_dom_failed")
                or (gained.get("http_status") is not None and int(gained["http_status"]) >= 400)
                or gained.get("accidental_noindex")
                or gained.get("invalid_jsonld")
            )
            if not dom_failed and self._funnel_checker is not None and gained.get("applied_live"):
                dom_check = await self._funnel_checker.verify_onpage_live_dom(
                    page_url,
                    expected_title=gained.get("patched_meta_title"),
                    expected_h1=gained.get("patched_h1_title"),
                    expect_indexable=gained.get("patched_is_indexable"),
                )
                gained["sentinel_onpage_dom"] = dom_check
                if not dom_check.get("ok", True):
                    dom_failed = True
                    drawback["reason_code"] = str(dom_check.get("reason") or "sentinel_dom_failed")
                    drawback["regression_detected"] = True

            if dom_failed:
                rb = await self._execute_tool_rollback(cycle, reason="immediate_sentinel_dom_failure")
                gained["rollback"] = rb
                drawback.setdefault("reason_code", "immediate_dom_failure")
                drawback["regression_detected"] = True
                cooldown_until = now + timedelta(days=_DEFAULT_ROLLBACK_COOLDOWN_DAYS)
                async with self._uow_factory() as uow:
                    res = await uow.agents.finalize_cycle_verdict(
                        int(cycle["id"]),
                        verdict="rollback",
                        phase="closed",
                        drawback_json=json.dumps(drawback, default=str),
                        gained_result_json=json.dumps(gained, default=str),
                        cooldown_until=cooldown_until,
                    )
                    await uow.commit()
                await self._ingest_lesson(
                    memory_type="seo_lesson",
                    agent_slug=str(cycle["agent_slug"]),
                    domain="toolbox24.org",
                    entity_type="agent_task_cycle",
                    entity_id=int(cycle["id"]),
                    content_text=(
                        f"Auto-rolled back {slug} immediately due to {drawback['reason_code']}; "
                        "30d cooldown enforced."
                    ),
                    importance=9,
                )
                return res or cycle

            # Advance to +14d GSC evaluation gate
            async with self._uow_factory() as uow:
                res = await uow.agents.update_cycle_gained(
                    int(cycle["id"]),
                    gained_result_json=json.dumps(gained, default=str),
                    drawback_json=json.dumps(drawback, default=str),
                    reevaluation_phase="d14",
                    reevaluation_due_at=now + timedelta(days=14),
                    reevaluation_verdict="pending",
                )
                await uow.commit()
            return res or cycle

        # 2) Delayed +14d / +28d GSC evaluation with noise-resistant site-trend normalization
        base_gsc = baseline.get("gsc_14d") or {}
        base_site = baseline.get("site_gsc_14d") or {}
        base_clicks = int(base_gsc.get("clicks") or 0)
        base_impr = int(base_gsc.get("impressions") or 0)
        base_ctr = float(base_gsc.get("ctr") or 0.0)

        post_gsc: dict[str, Any] = {}
        post_site: dict[str, Any] = {}
        async with self._uow_factory() as uow:
            max_gsc = await uow.analytics.get_max_gsc_date()
            if max_gsc is not None:
                post_gsc = await uow.analytics.get_page_window_metrics(
                    page_url=page_url,
                    start_date=max_gsc - timedelta(days=13),
                    end_date=max_gsc,
                )
                site_win = await uow.analytics.aggregate_window(days=14)
                post_site = site_win.get("gsc") or {}

        post_clicks = int(post_gsc.get("clicks") or 0)
        post_impr = int(post_gsc.get("impressions") or 0)
        post_ctr = float(post_gsc.get("ctr") or 0.0)
        gained["post_gsc_14d"] = post_gsc
        gained["post_site_gsc_14d"] = post_site

        site_base_clicks = int(base_site.get("clicks") or 0)
        site_post_clicks = int(post_site.get("clicks") or 0)
        site_click_change = (
            (site_post_clicks - site_base_clicks) / site_base_clicks
            if site_base_clicks >= _MIN_GSC_BASELINE_CLICKS
            else 0.0
        )

        site_base_ctr = float(base_site.get("ctr") or 0.0)
        site_post_ctr = float(post_site.get("ctr") or 0.0)
        site_ctr_change = (
            (site_post_ctr - site_base_ctr) / site_base_ctr
            if site_base_ctr > 0
            else 0.0
        )

        click_regressed = False
        ctr_regressed = False
        rel_click_delta: float | None = None
        rel_ctr_delta: float | None = None

        if post_gsc.get("days_populated", 0) >= 7:
            if base_clicks >= _MIN_GSC_BASELINE_CLICKS:
                page_click_change = (post_clicks - base_clicks) / base_clicks
                rel_click_delta = page_click_change - site_click_change
                if rel_click_delta < _RELATIVE_REGRESSION_THRESHOLD:
                    click_regressed = True
            if base_impr >= _MIN_GSC_BASELINE_IMPRESSIONS and base_ctr > 0:
                page_ctr_change = (post_ctr - base_ctr) / base_ctr
                rel_ctr_delta = page_ctr_change - site_ctr_change
                if rel_ctr_delta < _RELATIVE_REGRESSION_THRESHOLD:
                    ctr_regressed = True

        gained["deltas"] = {
            "rel_click_delta": round(rel_click_delta, 4) if rel_click_delta is not None else None,
            "rel_ctr_delta": round(rel_ctr_delta, 4) if rel_ctr_delta is not None else None,
            "site_click_change": round(site_click_change, 4),
        }

        if (click_regressed or ctr_regressed) and gained.get("applied_live"):
            rb = await self._execute_tool_rollback(cycle, reason="gsc_14d_relative_regression")
            gained["rollback"] = rb
            drawback["reason_code"] = "gsc_relative_regression"
            drawback["regression_detected"] = True
            drawback["deltas"] = gained["deltas"]
            cooldown_until = now + timedelta(days=_DEFAULT_ROLLBACK_COOLDOWN_DAYS)
            async with self._uow_factory() as uow:
                res = await uow.agents.finalize_cycle_verdict(
                    int(cycle["id"]),
                    verdict="rollback",
                    phase="closed",
                    drawback_json=json.dumps(drawback, default=str),
                    gained_result_json=json.dumps(gained, default=str),
                    cooldown_until=cooldown_until,
                )
                await uow.commit()
            await self._ingest_lesson(
                memory_type="seo_lesson",
                agent_slug=str(cycle["agent_slug"]),
                domain="toolbox24.org",
                entity_type="agent_task_cycle",
                entity_id=int(cycle["id"]),
                content_text=(
                    f"Rolled back {slug} after {phase} GSC regression "
                    f"(rel_click={rel_click_delta}, rel_ctr={rel_ctr_delta}); 30d cooldown."
                ),
                importance=9,
            )
            return res or cycle

        # Check improvement or iterate
        target_ctr_lift = float(aimed.get("ctr_lift_pct") or 0.0) / 100.0
        target_geo = int(aimed.get("min_geo_score") or 0)
        post_geo = int(gained.get("geo_score_after") or 0)
        improved = (
            (rel_click_delta is not None and rel_click_delta > 0.0)
            or (rel_ctr_delta is not None and rel_ctr_delta >= target_ctr_lift and post_ctr > base_ctr)
            or (target_geo > 0 and post_geo >= target_geo)
            or (post_impr > base_impr and not click_regressed and not ctr_regressed)
        )

        if improved or int(cycle["iteration"]) >= int(cycle["max_iterations"]):
            next_phase = "d28" if phase == "d14" else "closed"
            next_due = (now + timedelta(days=14)) if next_phase == "d28" else None
            verdict = "keep" if next_phase == "closed" else "pending"
            async with self._uow_factory() as uow:
                if next_phase == "closed":
                    res = await uow.agents.finalize_cycle_verdict(
                        int(cycle["id"]),
                        verdict="keep",
                        phase="closed",
                        drawback_json=json.dumps(drawback, default=str),
                        gained_result_json=json.dumps(gained, default=str),
                    )
                else:
                    res = await uow.agents.update_cycle_gained(
                        int(cycle["id"]),
                        gained_result_json=json.dumps(gained, default=str),
                        drawback_json=json.dumps(drawback, default=str),
                        reevaluation_phase=next_phase,
                        reevaluation_due_at=next_due,
                        reevaluation_verdict=verdict,
                    )
                await uow.commit()
            if improved:
                await self._ingest_lesson(
                    memory_type="geo_pattern" if cycle["agent_slug"] == "nova" else "seo_lesson",
                    agent_slug=str(cycle["agent_slug"]),
                    domain="toolbox24.org",
                    entity_type="agent_task_cycle",
                    entity_id=int(cycle["id"]),
                    content_text=f"Winning on-page edit on {slug} ({phase}): clicks {base_clicks}->{post_clicks}, CTR {base_ctr:.3f}->{post_ctr:.3f}.",
                    importance=8,
                )
            return res or cycle

        # Missed goal & iteration < max_iterations -> iterate once
        drawback["reason_code"] = "flat_seo_outcome"
        drawback["regression_detected"] = False
        async with self._uow_factory() as uow:
            res = await uow.agents.finalize_cycle_verdict(
                int(cycle["id"]),
                verdict="iterate",
                phase="closed",
                drawback_json=json.dumps(drawback, default=str),
                gained_result_json=json.dumps(gained, default=str),
            )
            await uow.commit()
        await self._enqueue_iteration(cycle, drawback=drawback)
        return res or cycle

    async def _evaluate_offpage_cycle(
        self,
        cycle: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        gained = _safe_json_loads(cycle.get("gained_result_json"))
        drawback = _safe_json_loads(cycle.get("drawback_json"))
        entity_type = str(cycle["entity_type"])
        entity_id = str(cycle["entity_id"])
        phase = str(cycle.get("reevaluation_phase") or "immediate")

        if entity_type == "backlink_action" and entity_id.isdigit() and self._funnel_checker is not None:
            aid = int(entity_id)
            async with self._uow_factory() as uow:
                act = await uow.backlinks.get_by_id(aid)
            if act and act.get("status") in {"submitted", "verified_live"}:
                dom_res = await self._funnel_checker.verify_live_backlink_dom(aid)
                gained["live_dom_check"] = dom_res
                fstatus = str(dom_res.get("funnel_check_status") or "")
                if fstatus == "verified_live":
                    next_phase = "d14" if phase == "d3" else ("d28" if phase == "d14" else "closed")
                    next_due = (
                        now + timedelta(days=11)
                        if next_phase == "d14"
                        else (now + timedelta(days=14) if next_phase == "d28" else None)
                    )
                    async with self._uow_factory() as uow:
                        if next_phase == "closed":
                            res = await uow.agents.finalize_cycle_verdict(
                                int(cycle["id"]),
                                verdict="keep",
                                phase="closed",
                                drawback_json=json.dumps(drawback, default=str),
                                gained_result_json=json.dumps(gained, default=str),
                            )
                        else:
                            res = await uow.agents.update_cycle_gained(
                                int(cycle["id"]),
                                gained_result_json=json.dumps(gained, default=str),
                                drawback_json=json.dumps(drawback, default=str),
                                reevaluation_phase=next_phase,
                                reevaluation_due_at=next_due,
                                reevaluation_verdict="pending",
                            )
                        await uow.commit()
                    await self._ingest_lesson(
                        memory_type="playbook",
                        agent_slug=str(cycle["agent_slug"]),
                        domain=str(act.get("target_domain") or ""),
                        entity_type="backlink_action",
                        entity_id=aid,
                        content_text=f"Verified live link maintained on {act.get('target_domain')} ({act.get('funnel')}).",
                        importance=8,
                    )
                    return res or cycle

                if fstatus in {"link_missing", "dead_404", "blocked"}:
                    drawback["reason_code"] = fstatus
                    drawback["regression_detected"] = True
                    can_iter = int(cycle["iteration"]) < int(cycle["max_iterations"]) and fstatus != "dead_404"
                    verdict = "iterate" if can_iter else "discard_target"
                    async with self._uow_factory() as uow:
                        res = await uow.agents.finalize_cycle_verdict(
                            int(cycle["id"]),
                            verdict=verdict,
                            phase="closed",
                            drawback_json=json.dumps(drawback, default=str),
                            gained_result_json=json.dumps(gained, default=str),
                        )
                        await uow.commit()
                    if can_iter:
                        await self._enqueue_iteration(cycle, drawback=drawback)
                    return res or cycle
            elif act and act.get("status") == "needs_human_action":
                drawback.setdefault("reason_code", str(act.get("needs_human_reason") or "human_verification"))
                drawback.setdefault("blocking_factor", "human_gate")
                async with self._uow_factory() as uow:
                    res = await uow.agents.finalize_cycle_verdict(
                        int(cycle["id"]),
                        verdict="escalate_human_browser",
                        phase="paused_human",
                        drawback_json=json.dumps(drawback, default=str),
                        gained_result_json=json.dumps(gained, default=str),
                    )
                    await uow.commit()
                return res or cycle
            elif act and act.get("status") == "rejected":
                drawback.setdefault("reason_code", "action_rejected")
                drawback.setdefault("blocking_factor", str(act.get("needs_human_reason") or "rejected"))
                async with self._uow_factory() as uow:
                    res = await uow.agents.finalize_cycle_verdict(
                        int(cycle["id"]),
                        verdict="discard_target",
                        phase="closed",
                        drawback_json=json.dumps(drawback, default=str),
                        gained_result_json=json.dumps(gained, default=str),
                    )
                    await uow.commit()
                return res or cycle
            elif act and act.get("status") == "failed":
                drawback.setdefault("reason_code", "action_failed")
                drawback.setdefault("blocking_factor", str(act.get("needs_human_reason") or "failed"))

        # Check linked task status so crashed/incomplete tasks never default to 'keep'
        linked_task_failed = False
        if cycle.get("task_id") is not None:
            async with self._uow_factory() as uow:
                linked_task = await uow.agents.get_task(int(cycle["task_id"]))
            if linked_task is not None and linked_task.get("status") == "failed":
                linked_task_failed = True
                drawback.setdefault("reason_code", "task_failed")
                drawback.setdefault("blocking_factor", "agent_task_failed")

        # Generic offpage outcome evaluation (Scout, Quill, Pulse, Forge)
        had_error = bool(
            linked_task_failed
            or not gained
            or gained.get("error")
            or (drawback.get("reason_code") and drawback.get("blocking_factor"))
        )
        if not gained and not linked_task_failed and not drawback.get("reason_code"):
            drawback["reason_code"] = "missing_gained_result"
            drawback["blocking_factor"] = "incomplete_cycle"
        if not had_error:
            async with self._uow_factory() as uow:
                res = await uow.agents.finalize_cycle_verdict(
                    int(cycle["id"]),
                    verdict="keep",
                    phase="closed",
                    drawback_json=json.dumps(drawback, default=str),
                    gained_result_json=json.dumps(gained, default=str),
                )
                await uow.commit()
            return res or cycle

        non_retryable_failure = bool(
            linked_task_failed
            or not gained
            or drawback.get("blocking_factor")
            in {"GitHubPermissionError", "HTTPStatusError", "PolicyDeniedError", "agent_task_failed", "incomplete_cycle"}
        )
        if not non_retryable_failure and int(cycle["iteration"]) < int(cycle["max_iterations"]):
            async with self._uow_factory() as uow:
                res = await uow.agents.finalize_cycle_verdict(
                    int(cycle["id"]),
                    verdict="iterate",
                    phase="closed",
                    drawback_json=json.dumps(drawback, default=str),
                    gained_result_json=json.dumps(gained, default=str),
                )
                await uow.commit()
            await self._enqueue_iteration(cycle, drawback=drawback)
            return res or cycle

        async with self._uow_factory() as uow:
            res = await uow.agents.finalize_cycle_verdict(
                int(cycle["id"]),
                verdict="discard_target",
                phase="closed",
                drawback_json=json.dumps(drawback, default=str),
                gained_result_json=json.dumps(gained, default=str),
            )
            await uow.commit()
        return res or cycle

    async def evaluate_due_cycles(
        self,
        *,
        now: datetime | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """Evaluate all due closed-loop cycles across On-Page and Off-Page channels."""
        ref = now or utcnow()
        async with self._uow_factory() as uow:
            due = await uow.agents.list_due_cycles(now=ref, limit=limit)

        evaluated: list[dict[str, Any]] = []
        counts: dict[str, int] = {
            "keep": 0,
            "iterate": 0,
            "rollback": 0,
            "discard_target": 0,
            "escalate_human_browser": 0,
            "pending": 0,
        }
        for cycle in due:
            try:
                if cycle["channel"] == "onpage_seo":
                    updated = await self._evaluate_onpage_cycle(cycle, now=ref)
                else:
                    updated = await self._evaluate_offpage_cycle(cycle, now=ref)
                v = str(updated.get("reevaluation_verdict") or "pending")
                counts[v] = counts.get(v, 0) + 1
                evaluated.append(
                    {
                        "cycle_id": updated["id"],
                        "agent_slug": updated["agent_slug"],
                        "channel": updated["channel"],
                        "entity_id": updated["entity_id"],
                        "verdict": v,
                    }
                )
            except Exception as exc:
                logger.warning("evaluate_cycle_error", cycle_id=cycle["id"], error=str(exc))

        return {"due_count": len(due), "counts": counts, "evaluated": evaluated}

    async def force_rollback_cycle(self, cycle_id: int, *, actor_id: str) -> dict[str, Any]:
        """Manually trigger rollback on an onpage_seo cycle from Office Room UI."""
        now = utcnow()
        async with self._uow_factory() as uow:
            cycle = await uow.agents.get_cycle(cycle_id)
            if cycle is None:
                raise NotFoundError(f"AgentTaskCycle #{cycle_id} not found")
        rb = await self._execute_tool_rollback(cycle, reason=f"manual_rollback:{actor_id}")
        gained = _safe_json_loads(cycle.get("gained_result_json"))
        gained["rollback"] = rb
        drawback = _safe_json_loads(cycle.get("drawback_json"))
        drawback["reason_code"] = "manual_owner_rollback"
        drawback["regression_detected"] = True
        async with self._uow_factory() as uow:
            updated = await uow.agents.finalize_cycle_verdict(
                cycle_id,
                verdict="rollback",
                phase="closed",
                drawback_json=json.dumps(drawback, default=str),
                gained_result_json=json.dumps(gained, default=str),
                cooldown_until=now + timedelta(days=_DEFAULT_ROLLBACK_COOLDOWN_DAYS),
            )
            await uow.commit()
        return {"cycle": updated, "rollback": rb}
