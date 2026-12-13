"""Atlas — Head Orchestrator governing OAS authority growth with a 0-token dirty-state gate."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from oas.agents.tool_executor import AgentToolExecutor
from oas.agents.tool_registry import get_tools_for_agent
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import AccountRole, AutonomyTier, BacklinkFunnel, SiteAuthState
from oas.domain.errors import (
    BrowserBusyHumanError,
    ConflictError,
    LlmUnavailableError,
    PolicyDeniedError,
    ProxyUnreachableError,
    QuietHoursError,
    TabBudgetExhaustedError,
)
from oas.infra.llm_gateway import LlmGateway
from oas.observability import get_logger
from oas.services.closed_loop_service import ClosedLoopService
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.goal_service import NORTH_STAR_TARGET_MAU, GoalService, compute_sprint_pacing
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_DELEGATABLE_SLUGS = {"scout", "quill", "navigator", "sentinel", "sage", "nova", "forge", "pulse"}
_ALL_11_FUNNELS: tuple[str, ...] = tuple(
    f.value for f in BacklinkFunnel if f != BacklinkFunnel.BROKEN_LINK
)
_HIGH_VELOCITY_DIRECT_FUNNELS = frozenset(
    {"embed_widget", "dev_marketplace", "github_awesome", "syndication_reclaim", "listicle_roundup"}
)
_COMPOUNDING_OUTREACH_FUNNELS = frozenset(
    {"broken_link", "digital_pr", "dataset_magnet", "contact_form"}
)
_PASSIVE_DIRECTORY_FUNNELS = frozenset({"directory_launchpad", "brand_profile"})
_FORGE_FUNNELS = frozenset({"github_awesome", "syndication_reclaim", "dataset_magnet", "embed_widget"})
_BROWSER_FUNNELS = frozenset({"brand_profile", "directory_launchpad", "contact_form", "digital_pr", "dev_marketplace"})
_DIRECTORY_SOFT_DAILY_CAP = 6


class OrchestratorService:
    """Self-governing Head Orchestrator (Atlas) with dirty-state hash skip & task execution."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        llm: LlmGateway,
        shared_context: SharedContextService,
        meeting_service: MeetingService,
        funnel_checker: FunnelCheckerService,
        memory_rag: MemoryRagService | None = None,
        closed_loop: ClosedLoopService | None = None,
        container_ref: Any | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._llm = llm
        self._shared_context = shared_context
        self._meetings = meeting_service
        self._funnel_checker = funnel_checker
        self._memory_rag = memory_rag
        self._closed_loop = closed_loop
        self._container = container_ref
        self._last_state_hash: str | None = None
        self._funnel_cursor: int = 0

    async def get_authority_digest(self) -> dict[str, Any]:
        """Collect compact operational, authority & Growth CEO sprint KPIs without raw logs."""
        now = utcnow()
        since_30d = now - timedelta(days=30)
        resolved_ga4: str | None = None
        resolved_gsc: str | None = None
        if self._container is not None and hasattr(self._container, "analytics"):
            try:
                res_src = await self._container.analytics._resolve_sources()
                if isinstance(res_src, dict):
                    resolved_ga4 = res_src.get("ga4_property_id")
                    resolved_gsc = res_src.get("gsc_site_url")
            except Exception:
                pass

        async with self._uow_factory() as uow:
            _, prospects_new = await uow.prospects.list_filtered(status="discovered", limit=1)
            _, drafts_pending = await uow.drafts.list_filtered(status="pending_approval", limit=1)
            actions, _ = await uow.backlinks.list_filtered(limit=500)
            _, replies_unclassified = await uow.replies.list_filtered(classification="unclassified", limit=1)
            _, open_bugs = await uow.bugs.list_filtered(status="open", limit=1)
            usage_today = await uow.agents.get_daily_usage_summary()

            outreach_30d = await uow.outreach.funnel_counts_since(since_30d)
            replies_30d = await uow.replies.count_since(since_30d)
            wins_30d = await uow.replies.count_since(since_30d, classification="positive")
            cycle_scorecard = await uow.agents.get_cycle_scorecard_summary()

            mau_info = await uow.analytics.get_rolling_28d_mau(ga4_property_id=resolved_ga4)
            max_gsc = await uow.analytics.get_max_gsc_date(property_key=resolved_gsc)
            gaining_pages = await uow.analytics.list_top_gaining_pages(
                limit=5, ga4_property_id=resolved_ga4, gsc_site_url=resolved_gsc
            )
            striking_pages, _ = await uow.analytics.list_page_opportunities(
                filter_mode="striking_distance",
                ga4_property_id=resolved_ga4,
                gsc_site_url=resolved_gsc,
                limit=5,
            )
            if not striking_pages:
                striking_pages, _ = await uow.analytics.list_page_opportunities(
                    filter_mode="all",
                    min_impressions=50,
                    ga4_property_id=resolved_ga4,
                    gsc_site_url=resolved_gsc,
                    limit=5,
                )
            north_star_goal = await uow.goals.get_by_metric_keys(
                ("ga4.active_users_28d", "ga4_active_users_28d")
            )
            cooldown_entries = await uow.agents.list_context_entries(
                categories=["funnel_cooldown"], limit=25
            )

        manual_paused_funnels: set[str] = set()
        for ce in cooldown_entries:
            try:
                cp = json.loads(ce.get("payload_json") or "{}")
                if isinstance(cp, dict) and cp.get("funnel"):
                    manual_paused_funnels.add(str(cp["funnel"]))
            except ValueError:
                pass

        funnel_roi: dict[str, dict[str, Any]] = {}
        cutoff_30d_naive = since_30d.replace(tzinfo=None)
        for fn in _ALL_11_FUNNELS:
            vtier = (
                "high_velocity_direct"
                if fn in _HIGH_VELOCITY_DIRECT_FUNNELS
                else (
                    "passive_directory"
                    if fn in _PASSIVE_DIRECTORY_FUNNELS
                    else "compounding_outreach"
                )
            )
            funnel_roi[fn] = {
                "attempts_30d": 0,
                "wins_30d": 0,
                "cost_usd": 0.0,
                "win_rate": 0.0,
                "cost_per_win": 0.0,
                "velocity_tier": vtier,
                "paused": fn in manual_paused_funnels,
            }

        for act in actions:
            fn = str(act.get("funnel") or "")
            if fn not in funnel_roi:
                continue
            created = act.get("created_at")
            if isinstance(created, datetime) and created.replace(tzinfo=None) < cutoff_30d_naive:
                continue
            st = funnel_roi[fn]
            if act.get("status") in {"submitted", "verified_live", "failed", "rejected"}:
                st["attempts_30d"] += 1
                st["cost_usd"] = round(float(st["cost_usd"]) + float(act.get("cost_usd") or 0.0), 4)
            if act.get("funnel_check_status") == "verified_live" or act.get("status") == "verified_live":
                st["wins_30d"] += 1

        for _fn, st in funnel_roi.items():
            att = int(st["attempts_30d"])
            wins = int(st["wins_30d"])
            st["win_rate"] = round(wins / att, 4) if att > 0 else 0.0
            st["cost_per_win"] = round(float(st["cost_usd"]) / wins, 4) if wins > 0 else float(st["cost_usd"])
            if att >= 10 and wins == 0:
                st["paused"] = True

        onpage_stats = cycle_scorecard.get("by_channel", {}).get("onpage_seo", {})
        onpage_keep = int(onpage_stats.get("keep", 0))
        onpage_rb = int(onpage_stats.get("rollback", 0))
        onpage_eval = onpage_keep + onpage_rb
        onpage_roi = {
            "cycles_evaluated": onpage_eval,
            "keep": onpage_keep,
            "rollback": onpage_rb,
            "pass_rate": round(onpage_keep / onpage_eval, 4) if onpage_eval > 0 else 1.0,
        }
        email_roi = {
            "emails_sent_30d": int(outreach_30d.get("emails_sent", 0)),
            "replies_30d": replies_30d,
            "wins_30d": wins_30d,
            "bounce_rate_30d": float(outreach_30d.get("bounce_rate", 0.0)),
        }

        today_local = now.date()
        goals_svc = getattr(self._container, "goals", None) if self._container is not None else None
        if isinstance(goals_svc, GoalService):
            candidate_day = goals_svc._today_local(now)
            if isinstance(candidate_day, date) and not isinstance(candidate_day, datetime):
                today_local = candidate_day
        pacing = compute_sprint_pacing(
            north_star_goal,
            current_mau=float(mau_info["mau_28d"]),
            today_local=today_local,
        )

        best_direct_funnel = max(
            _HIGH_VELOCITY_DIRECT_FUNNELS,
            key=lambda fn: (
                funnel_roi.get(fn, {}).get("wins_30d", 0),
                -funnel_roi.get(fn, {}).get("attempts_30d", 0),
            ),
        )
        if striking_pages:
            top_sd = striking_pages[0].get("page_url")
            priority_shift = f"Prioritize CTR/GEO lifts on {top_sd} + scale {best_direct_funnel}"
        elif gaining_pages:
            top_g = gaining_pages[0].get("page_url")
            priority_shift = f"Boost momentum on {top_g} via link_target_boost & {best_direct_funnel}"
        else:
            priority_shift = f"Accelerate direct traffic via {best_direct_funnel} + striking-distance SEO"

        runnable_actions = sum(1 for a in actions if a.get("status") in {"discovered", "approved"})
        unverified_subs = sum(
            1
            for a in actions
            if a.get("status") in {"submitted", "verified_live"} and a.get("funnel_check_status") is None
        )
        verified_live = sum(1 for a in actions if a.get("funnel_check_status") == "verified_live")

        return {
            "pending_prospects": prospects_new,
            "pending_drafts_approval": drafts_pending,
            "runnable_backlink_actions": runnable_actions,
            "unverified_submissions": unverified_subs,
            "verified_live_backlinks": verified_live,
            "unread_replies": replies_unclassified,
            "open_bugs": open_bugs,
            "daily_tokens_used": usage_today["total_tokens"],
            "daily_cost_usd": usage_today["est_cost_usd"],
            "growth_ceo_pace": {
                **pacing,
                "target_mau": int(pacing.get("target_mau") or NORTH_STAR_TARGET_MAU),
                "mau_7d_ago": mau_info["mau_7d_ago"],
                "mau_7d_delta_pct": mau_info["mau_7d_delta_pct"],
                "mau_source": mau_info["source"],
                "channel_split": mau_info["channel_split"],
                "gsc_max_date": max_gsc.isoformat() if max_gsc else None,
                "top_5_gaining_urls": gaining_pages,
                "top_5_striking_distance_urls": [
                    {
                        "page_url": s.get("page_url"),
                        "gsc_impressions": s.get("gsc_impressions"),
                        "gsc_ctr": s.get("gsc_ctr"),
                        "gsc_position": s.get("gsc_position"),
                        "top_query": s.get("top_query"),
                    }
                    for s in striking_pages[:5]
                ],
                "channel_roi_30d": {
                    "onpage_seo": onpage_roi,
                    "offpage_funnels": funnel_roi,
                    "email_outreach": email_roi,
                },
                "recommended_priority_shift": priority_shift,
            },
        }

    @staticmethod
    def compute_state_hash(digest: dict[str, Any]) -> str:
        ceo_pace = digest.get("growth_ceo_pace") or {}
        relevant = {
            "pending_prospects": digest.get("pending_prospects", 0),
            "pending_drafts_approval": digest.get("pending_drafts_approval", 0),
            "runnable_backlink_actions": digest.get("runnable_backlink_actions", 0),
            "unverified_submissions": digest.get("unverified_submissions", 0),
            "unread_replies": digest.get("unread_replies", 0),
            "open_bugs": digest.get("open_bugs", 0),
            "mau_28d": ceo_pace.get("current_mau", 0),
            "gsc_max_date": ceo_pace.get("gsc_max_date"),
        }
        return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _has_active_task(
        active_tasks: list[dict[str, Any]],
        agent_slug: str,
        *,
        entity_key: str | None = None,
        entity_val: int | None = None,
    ) -> bool:
        for t in active_tasks:
            if t.get("assigned_agent_slug") != agent_slug:
                continue
            if t.get("status") not in {"queued", "running"}:
                continue
            if entity_key is None:
                return True
            try:
                inp = json.loads(t.get("input_json") or "{}")
            except ValueError:
                inp = {}
            if inp.get(entity_key) == entity_val:
                return True
        return False

    async def tick(self, *, force: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
        """Run Atlas orchestration cycle with a 0-token dirty-state gate and deduplicated funnel wiring."""
        await self._shared_context.ensure_default_souls_seeded()
        digest = await self.get_authority_digest()
        state_hash = self.compute_state_hash(digest)

        if not force and self._last_state_hash == state_hash:
            return {
                "status": "skipped_unchanged",
                "tokens_used": 0,
                "state_hash": state_hash,
                "delegated": [],
            }
        self._last_state_hash = state_hash

        await self._shared_context.set_agent_status(
            "atlas", status="thinking", current_activity=f"Evaluating authority state ({trigger})"
        )
        try:
            delegated: list[dict[str, Any]] = []
            now = utcnow()
            moderation_cutoff = now - timedelta(hours=72)
            loop_eval_summary: dict[str, Any] | None = None
            if self._closed_loop is not None:
                loop_eval_summary = await self._closed_loop.evaluate_due_cycles(now=now, limit=25)
            goals_svc = getattr(self._container, "goals", None) if self._container is not None else None
            if isinstance(goals_svc, GoalService):
                try:
                    await goals_svc.ensure_north_star_sprint_goal()
                except Exception as exc:
                    logger.debug("north_star_goal_seed_skipped", error=str(exc))

            async with self._uow_factory() as uow:
                queued_tasks = await uow.agents.list_tasks(status="queued", limit=200)
                running_tasks = await uow.agents.list_tasks(status="running", limit=100)
                active_tasks = [*queued_tasks, *running_tasks]
                actions, _ = await uow.backlinks.list_filtered(limit=300)
                dir_submitted_24h = await uow.backlinks.count_submitted_since(
                    since=now - timedelta(hours=24),
                    funnels=tuple(_PASSIVE_DIRECTORY_FUNNELS),
                )
                blocked_domains_list, _ = await uow.target_domains.list_filtered(
                    auth_state=SiteAuthState.BLOCKED.value,
                    include_blocked=True,
                    limit=500,
                )
                blocked_domains = {str(d.get("domain") or "").lower() for d in blocked_domains_list}
                atlas_prof = await uow.agents.get_profile("atlas")
                recent_sage_tasks = await uow.agents.list_tasks(agent_slug="sage", limit=1)
                recent_nova_tasks = await uow.agents.list_tasks(agent_slug="nova", limit=1)
                ctx_cooldown_boost = await uow.agents.list_context_entries(
                    categories=["funnel_cooldown", "link_target_boost"], limit=40
                )

            # Deduplicated link_target_boost publication for newly surging top-5 URLs
            already_boosted_urls: set[str] = set()
            explicit_paused_funnels: set[str] = set()
            for ce in ctx_cooldown_boost:
                cat = ce.get("category")
                try:
                    cp = json.loads(ce.get("payload_json") or "{}")
                except ValueError:
                    cp = {}
                if cat == "funnel_cooldown" and isinstance(cp, dict) and cp.get("funnel"):
                    explicit_paused_funnels.add(str(cp["funnel"]))
                elif cat == "link_target_boost" and isinstance(cp, dict):
                    for item in cp.get("pages", []) or []:
                        if isinstance(item, dict) and item.get("page_url"):
                            already_boosted_urls.add(str(item["page_url"]))

            ceo_pace = digest.get("growth_ceo_pace") or {}
            new_gainers = [
                g
                for g in (ceo_pace.get("top_5_gaining_urls") or [])
                if g.get("page_url") and str(g["page_url"]) not in already_boosted_urls
            ]
            if new_gainers:
                await self._shared_context.publish(
                    author_agent_slug="atlas",
                    category="link_target_boost",
                    summary_text=f"Growth CEO boost: double down on {len(new_gainers)} top-gaining tool URL(s).",
                    payload={"pages": new_gainers},
                    importance=8,
                    ttl_hours=168,
                )

            # Compute funnel ROI & 7-day pause list for zero-win high-attempt funnels
            funnel_stats: dict[str, dict[str, Any]] = {}
            paused_cutoff = now - timedelta(days=7)
            for act in actions:
                fn = str(act.get("funnel") or "")
                st = funnel_stats.setdefault(fn, {"attempts": 0, "wins": 0, "cost_usd": 0.0, "last_at": None})
                if act.get("status") in {"submitted", "verified_live", "failed", "rejected"}:
                    st["attempts"] += 1
                    st["cost_usd"] += float(act.get("cost_usd") or 0.0)
                    c_at = act.get("created_at")
                    if c_at is not None and (st["last_at"] is None or c_at > st["last_at"]):
                        st["last_at"] = c_at
                if act.get("funnel_check_status") == "verified_live" or act.get("status") == "verified_live":
                    st["wins"] += 1

            paused_funnels = explicit_paused_funnels | {
                fn
                for fn, st in funnel_stats.items()
                if st["attempts"] >= 10
                and st["wins"] == 0
                and st["last_at"] is not None
                and st["last_at"] >= paused_cutoff
            }
            dir_soft_exhausted = dir_submitted_24h >= _DIRECTORY_SOFT_DAILY_CAP

            def _ceo_funnel_score(fn: str) -> float:
                st = funnel_stats.get(fn, {})
                att = int(st.get("attempts", 0))
                wins = int(st.get("wins", 0))
                cost_per_win = (float(st.get("cost_usd", 0.0)) / wins) if wins > 0 else 0.0
                if fn in _HIGH_VELOCITY_DIRECT_FUNNELS:
                    tier_w = 2.0
                elif fn in _PASSIVE_DIRECTORY_FUNNELS:
                    tier_w = 0.7
                else:
                    tier_w = 1.3
                return (tier_w * ((wins + 1.0) / (att + 2.0))) / (1.0 + cost_per_win)

            eligible_funnels = [
                f
                for f in _ALL_11_FUNNELS
                if f not in paused_funnels
                and not (dir_soft_exhausted and f in _PASSIVE_DIRECTORY_FUNNELS)
            ]
            if not eligible_funnels:
                eligible_funnels = [f for f in _ALL_11_FUNNELS if f not in paused_funnels] or list(_ALL_11_FUNNELS)
            eligible_funnels.sort(key=_ceo_funnel_score, reverse=True)
            chosen_funnel = eligible_funnels[self._funnel_cursor % len(eligible_funnels)]
            self._funnel_cursor += 1

            # 1) Sentinel preflight for discovered actions (cap 5, skip blocked domains)
            sentinel_count = 0
            for act in actions:
                if sentinel_count >= 5:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                if dom in blocked_domains:
                    continue
                if act.get("status") in {"discovered", "pending_approval"} and act.get("funnel_check_status") is None:
                    if not self._has_active_task(active_tasks, "sentinel", entity_key="action_id", entity_val=aid):
                        t = await self.delegate_task(
                            agent_slug="sentinel",
                            title=f"Preflight check #{aid} ({dom})",
                            objective=f"Pre-check funnel target {act.get('target_url')}",
                            input_data={"action_id": aid, "phase": "preflight"},
                            priority=80,
                        )
                        delegated.append(t)
                        active_tasks.append(t)
                        sentinel_count += 1

            # 2) Sentinel post-verify for submitted actions (72h cooldown on pending_moderation)
            for act in actions:
                if sentinel_count >= 5:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                if act.get("status") not in {"submitted", "verified_live"}:
                    continue
                fstatus = act.get("funnel_check_status")
                fchecked = act.get("funnel_checked_at")
                needs_post = fstatus is None or (
                    fstatus == "pending_moderation" and (fchecked is None or fchecked < moderation_cutoff)
                )
                if needs_post and not self._has_active_task(
                    active_tasks, "sentinel", entity_key="action_id", entity_val=aid
                ):
                    t = await self.delegate_task(
                        agent_slug="sentinel",
                        title=f"Verify live link #{aid} ({dom})",
                        objective=f"Verify DOM backlink on {act.get('result_url') or act.get('target_url')}",
                        input_data={"action_id": aid, "phase": "post"},
                        priority=85,
                    )
                    delegated.append(t)
                    active_tasks.append(t)
                    sentinel_count += 1

            # 2b) Policy-gated auto-approval sweep on preflight-checked pending_approval actions
            if self._container is not None and hasattr(self._container, "backlinks"):
                for act in actions:
                    if act.get("status") != "pending_approval":
                        continue
                    fn_name = str(act.get("funnel") or "")
                    dom = str(act.get("target_domain") or "").lower()
                    if dom in blocked_domains or fn_name in paused_funnels:
                        continue
                    fstatus = act.get("funnel_check_status")
                    if fn_name in _BROWSER_FUNNELS and fstatus != "preflight_ok":
                        continue
                    if fstatus in {"dead_404", "blocked", "robots_disallowed", "toxic_link_farm", "github_fork_disabled"}:
                        continue
                    aid = int(act["id"])
                    try:
                        app_res = await self._container.backlinks.approve_action(
                            aid,
                            enqueue_execution=False,
                            actor_id="agent:atlas",
                            actor_scopes={"worker"},
                            correlation_id="atlas-auto-approve",
                            is_auto_cycle=True,
                        )
                        if isinstance(app_res, dict) and isinstance(app_res.get("action"), dict):
                            act["status"] = app_res["action"].get("status", "approved")
                    except PolicyDeniedError:
                        continue
                    except Exception:
                        continue

            # 3) Navigator execution for approved browser actions (cap 3, respect 6/day soft directory cap)
            nav_count = 0
            dir_dispatched = 0
            for act in actions:
                if nav_count >= 3:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                fn = str(act.get("funnel") or "")
                if dom in blocked_domains or fn in paused_funnels:
                    continue
                if fn not in _BROWSER_FUNNELS:
                    continue
                if fn in _PASSIVE_DIRECTORY_FUNNELS and (dir_submitted_24h + dir_dispatched) >= _DIRECTORY_SOFT_DAILY_CAP:
                    continue
                if act.get("status") == "approved" and act.get("funnel_check_status") not in {"dead_404", "blocked"}:
                    if not self._has_active_task(active_tasks, "navigator", entity_key="action_id", entity_val=aid):
                        t = await self.delegate_task(
                            agent_slug="navigator",
                            title=f"Execute approved funnel #{aid} ({dom})",
                            objective=f"Execute submission on {act.get('target_url')}",
                            input_data={"action_id": aid},
                            priority=80 if fn in _HIGH_VELOCITY_DIRECT_FUNNELS else 70,
                        )
                        delegated.append(t)
                        active_tasks.append(t)
                        nav_count += 1
                        if fn in _PASSIVE_DIRECTORY_FUNNELS:
                            dir_dispatched += 1

            # 3b) Forge execution prioritized for high-velocity direct funnels + open bugs
            forge_count = 0
            for act in actions:
                if forge_count >= 2:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                fn = str(act.get("funnel") or "")
                if dom in blocked_domains or fn not in _FORGE_FUNNELS or fn in paused_funnels:
                    continue
                if act.get("status") == "approved" and not self._has_active_task(
                    active_tasks, "forge", entity_key="action_id", entity_val=aid
                ):
                    t = await self.delegate_task(
                        agent_slug="forge",
                        title=f"Forge {fn} #{aid} ({dom})",
                        objective=f"Execute {fn} on {act.get('target_url')}",
                        input_data={"action_id": aid, "funnel": fn},
                        priority=82 if fn in _HIGH_VELOCITY_DIRECT_FUNNELS else 74,
                    )
                    delegated.append(t)
                    active_tasks.append(t)
                    forge_count += 1
            if digest["open_bugs"] > 0 and forge_count == 0 and not self._has_active_task(active_tasks, "forge"):
                t = await self.delegate_task(
                    agent_slug="forge",
                    title="Triage open SEO bugs & autofix PRs",
                    objective="Check open seo_audit bugs and prepare validated autofix PR proposals.",
                    input_data={"mode": "bug_autofix"},
                    priority=62,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 4) Quill batch drafting for discovered prospects (cap 5 via batch)
            if digest["pending_prospects"] > 0 and not self._has_active_task(active_tasks, "quill"):
                t = await self.delegate_task(
                    agent_slug="quill",
                    title="Draft personalized outreach batch",
                    objective=f"Create grounded pending_approval drafts for up to 5 of {digest['pending_prospects']} prospects.",
                    input_data={"limit": 5},
                    priority=70,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 5) Pulse inbox sync & triage when unread replies exist
            if digest["unread_replies"] > 0 and not self._has_active_task(active_tasks, "pulse"):
                t = await self.delegate_task(
                    agent_slug="pulse",
                    title="Sync & triage unread replies",
                    objective=f"Sync active outreach inboxes and triage {digest['unread_replies']} unread replies.",
                    input_data={},
                    priority=80,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 6) Scout discovery rotating across all 11 funnels & 4 discovery modes
            if (
                digest["pending_prospects"] == 0 or digest["runnable_backlink_actions"] < 5
            ) and not self._has_active_task(active_tasks, "scout"):
                t = await self.delegate_task(
                    agent_slug="scout",
                    title=f"Discover prospects & {chosen_funnel} targets",
                    objective="Run queued discovery queries, email verification, and multi-funnel discovery.",
                    input_data={"max_queries": 3, "funnel": chosen_funnel, "limit": 5},
                    priority=60,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 6b) Sage live SEO audit + keyword research + indexing + DB CTR fixes on striking-distance URLs
            sage_stale = True
            if recent_sage_tasks:
                last_sage_at = recent_sage_tasks[0].get("created_at")
                if last_sage_at is not None and last_sage_at >= (now - timedelta(hours=12)):
                    sage_stale = False
            striking_urls = [
                str(s["page_url"])
                for s in (ceo_pace.get("top_5_striking_distance_urls") or [])
                if s.get("page_url")
            ][:5]
            if (sage_stale or digest["open_bugs"] > 0) and not self._has_active_task(active_tasks, "sage"):
                t = await self.delegate_task(
                    agent_slug="sage",
                    title="Run live SEO audit, keyword & indexing cycle",
                    objective="Audit striking-distance pages, research keywords, apply safe DB CTR/indexability fixes, and submit unindexed URLs.",
                    input_data={
                        "limit": 5,
                        "check_internal_links": True,
                        "fetch_cwv": None,
                        "priority_urls": striking_urls,
                    },
                    priority=72 if striking_urls else 65,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 6c) Nova 5-Pillar GEO & Schema Fixer when stale (>12h)
            nova_stale = True
            if recent_nova_tasks:
                last_nova_at = recent_nova_tasks[0].get("created_at")
                if last_nova_at is not None and last_nova_at >= (now - timedelta(hours=12)):
                    nova_stale = False
            if nova_stale and not self._has_active_task(active_tasks, "nova"):
                t = await self.delegate_task(
                    agent_slug="nova",
                    title="Run 5-Pillar GEO & Schema fixer cycle",
                    objective="Identify low-GEO (<75) or schema-failing pages and enrich JSON-LD, FAQs, and internal links.",
                    input_data={"limit": 3},
                    priority=63,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 7) Optional Atlas LLM strategic review (only if enabled & configured)
            if atlas_prof and atlas_prof.get("enabled") and self._llm.configured:
                ctx_block = await self._shared_context.build_context_window(for_agent_slug="atlas")
                tools_schema = [
                    {"name": t.name, "description": t.description, "parameters": t.parameters}
                    for t in get_tools_for_agent("atlas")
                ]
                static_sys = (
                    f"{atlas_prof['soul_md']}\n\nINSTRUCTIONS:\n{atlas_prof['instructions_md']}\n"
                    f"ALLOWED TOOLS:\n{json.dumps(tools_schema)}\n"
                    'Respond strictly as JSON: {"priority_summary": "...", "delegations": [{"agent_slug": "...", "title": "...", "objective": "...", "priority": 50}]}'
                )
                dynamic_usr = f"AUTHORITY DIGEST:\n{json.dumps(digest)}\n\n{ctx_block}"
                res = await self._llm.complete(
                    agent_slug="atlas",
                    static_system_prompt=static_sys,
                    dynamic_user_prompt=dynamic_usr,
                    role_cap_key="atlas",
                    max_output_tokens=500,
                    model_override=atlas_prof.get("model_override"),
                    expect_json=True,
                )
                if res.ok and res.parsed_json:
                    summary = str(res.parsed_json.get("priority_summary") or "").strip()
                    if summary:
                        await self._shared_context.publish(
                            author_agent_slug="atlas",
                            category="authority_metric",
                            summary_text=summary,
                            payload=digest,
                            importance=7,
                            ttl_hours=24,
                        )
                    for item in (res.parsed_json.get("delegations") or [])[:3]:
                        if not isinstance(item, dict):
                            continue
                        target_slug = str(item.get("agent_slug") or "").strip().lower()
                        if target_slug not in _DELEGATABLE_SLUGS:
                            continue
                        if self._has_active_task(active_tasks, target_slug):
                            continue
                        t = await self.delegate_task(
                            agent_slug=target_slug,
                            title=str(item.get("title") or "Delegated task"),
                            objective=str(item.get("objective") or item.get("title") or ""),
                            priority=int(item.get("priority") or 55),
                        )
                        delegated.append(t)
                        active_tasks.append(t)

            return {
                "status": "evaluated",
                "state_hash": state_hash,
                "digest": digest,
                "delegated": delegated,
                "paused_funnels": sorted(paused_funnels),
                "closed_loop_eval": loop_eval_summary,
            }
        finally:
            await self._shared_context.set_agent_status("atlas", status="idle", current_activity=None)

    async def delegate_task(
        self,
        *,
        agent_slug: str,
        title: str,
        objective: str,
        input_data: dict[str, Any] | None = None,
        priority: int = 50,
        created_by: str = "atlas",
        enqueue_job: bool = True,
    ) -> dict[str, Any]:
        slug = agent_slug.strip().lower()
        if slug not in _DELEGATABLE_SLUGS:
            raise ValueError(f"Unknown or non-delegatable agent_slug: {agent_slug}")

        async with self._uow_factory() as uow:
            task = await uow.agents.create_task(
                assigned_agent_slug=slug,
                created_by_slug=created_by,
                title=title,
                objective=objective,
                input_json=json.dumps(input_data or {}, ensure_ascii=False),
                priority=priority,
            )
            if enqueue_job:
                await uow.jobs.enqueue(
                    job_type="agent_task_execute",
                    payload_json=json.dumps({"task_id": task["id"]}),
                    idempotency_key=f"agent-task-{task['id']}",
                    priority=priority,
                )
            await uow.commit()

        await self._shared_context.broadcast_office_event(
            "task_delegated",
            {"task_id": task["id"], "agent_slug": slug, "title": title, "created_by": created_by},
        )
        return task

    async def execute_task(self, task_id: int) -> dict[str, Any]:
        """Execute a delegated AgentTask using the assigned employee's deterministic/LLM path."""
        async with self._uow_factory() as uow:
            task = await uow.agents.get_task(task_id)
            if task is None:
                raise ValueError(f"AgentTask #{task_id} not found")
            await uow.agents.update_task_status(task_id, status="running")
            await uow.commit()

        slug = str(task["assigned_agent_slug"])
        await self._shared_context.set_agent_status(
            slug, status="working", current_task_id=task_id, current_activity=task["title"]
        )
        active_cycle_id: int | None = None
        try:
            input_data = json.loads(task.get("input_json") or "{}")
            output: dict[str, Any] = {"summary": "completed"}
            iteration = max(1, min(2, int(input_data.get("iteration") or 1)))
            parent_cycle_id = (
                int(input_data["parent_cycle_id"])
                if input_data.get("parent_cycle_id") is not None
                else None
            )

            async def _start_tracked_cycle(
                *,
                channel: str,
                entity_type: str,
                entity_id: str,
                aimed_result: dict[str, Any],
                page_url: str | None = None,
            ) -> dict[str, Any] | None:
                nonlocal active_cycle_id
                if self._closed_loop is None:
                    return None
                try:
                    started = await self._closed_loop.start_cycle(
                        task_id=task_id,
                        agent_slug=slug,
                        channel=channel,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        assigned_task={"title": task["title"], "objective": task["objective"], **input_data},
                        aimed_result=aimed_result,
                        page_url=page_url,
                        iteration=iteration,
                        parent_cycle_id=parent_cycle_id,
                    )
                    if started and started.get("id"):
                        active_cycle_id = int(started["id"])
                    return started
                except ConflictError as exc:
                    logger.info("closed_loop_cycle_locked", slug=slug, entity_id=entity_id, reason=str(exc))
                    return {"locked": True, "reason": str(exc)}

            if slug == "sentinel":
                if input_data.get("action_id"):
                    phase = str(input_data.get("phase") or "post")
                    aid = int(input_data["action_id"])
                    cycle = await _start_tracked_cycle(
                        channel="offpage_seo",
                        entity_type="backlink_action",
                        entity_id=str(aid),
                        aimed_result={"live_backlink": True},
                    )
                    output = (
                        await self._funnel_checker.check_funnel_preflight(aid)
                        if phase == "preflight"
                        else await self._funnel_checker.verify_live_backlink_dom(aid)
                    )
                    if self._closed_loop is not None and cycle and cycle.get("id"):
                        fstatus = str(output.get("funnel_check_status") or "")
                        await self._closed_loop.record_gained_result(
                            int(cycle["id"]),
                            gained_result={"funnel_check_status": fstatus, "evidence": output.get("evidence")},
                            immediate_failure=fstatus in {"dead_404", "blocked", "link_missing"},
                        )
                else:
                    output = await self._funnel_checker.run_sweep(limit=int(input_data.get("limit") or 20))

            elif slug == "navigator" and self._container is not None:
                if not input_data.get("action_id"):
                    output = {"skipped": True, "reason": "no_action_id"}
                else:
                    aid = int(input_data["action_id"])
                    async with self._uow_factory() as uow:
                        current_act = await uow.backlinks.get_by_id(aid)
                    if current_act is not None and current_act.get("status") in {
                        "submitted",
                        "verified_live",
                        "needs_human_action",
                        "rejected",
                    }:
                        output = {
                            "skipped": True,
                            "reason": f"action_already_{current_act.get('status')}",
                            "action_id": aid,
                        }
                    else:
                        cycle = await _start_tracked_cycle(
                            channel="offpage_seo",
                            entity_type="backlink_action",
                            entity_id=str(aid),
                            aimed_result={"live_backlink_or_moderation": True},
                        )
                        pre = await self._funnel_checker.check_funnel_preflight(aid)
                        pre_status = str(pre.get("funnel_check_status") or "")
                        if pre_status in {"dead_404", "blocked"}:
                            output = {"skipped": True, "reason": f"preflight_{pre_status}", "preflight": pre}
                            if self._closed_loop is not None and cycle and cycle.get("id"):
                                await self._closed_loop.record_gained_result(
                                    int(cycle["id"]),
                                    gained_result=output,
                                    drawback={"reason_code": f"preflight_{pre_status}", "blocking_factor": pre_status},
                                    immediate_failure=True,
                                )
                        else:
                            exec_res = await self._container.backlinks.execute_action(
                                aid,
                                actor_id="agent:navigator",
                                actor_scopes={"worker"},
                                correlation_id=f"task-{task_id}",
                            )
                            post_res = None
                            if isinstance(exec_res, dict) and exec_res.get("status") == "submitted":
                                post_res = await self._funnel_checker.verify_live_backlink_dom(aid)
                            output = {"execution": exec_res, "post_verify": post_res}
                            if self._closed_loop is not None and cycle and cycle.get("id") and isinstance(exec_res, dict):
                                st = str(exec_res.get("status") or "")
                                await self._closed_loop.record_gained_result(
                                    int(cycle["id"]),
                                    gained_result={
                                        "status": st,
                                        "result_url": exec_res.get("result_url"),
                                        "cost_usd": exec_res.get("cost_usd", 0.0),
                                        "post_verify": post_res,
                                    },
                                    needs_human_browser=(st == "needs_human_action"),
                                    immediate_failure=(st == "failed"),
                                    delayed_days=3 if st in {"submitted", "verified_live"} else None,
                                )

            elif slug == "forge" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                if input_data.get("action_id"):
                    aid = int(input_data["action_id"])
                    fn = str(input_data.get("funnel") or "github_awesome")
                    async with self._uow_factory() as uow:
                        current_act = await uow.backlinks.get_by_id(aid)
                        all_acts, _ = await uow.backlinks.list_filtered(funnel=fn, limit=200)
                    if current_act is not None and current_act.get("status") in {
                        "submitted",
                        "verified_live",
                        "needs_human_action",
                        "rejected",
                    }:
                        output = {
                            "skipped": True,
                            "reason": f"action_already_{current_act.get('status')}",
                            "action_id": aid,
                        }
                    else:
                        # Enforce Forge daily/weekly caps + (funnel, target_url) safety
                        now_utc = utcnow()
                        day_ago = now_utc - timedelta(hours=24)
                        week_ago = now_utc - timedelta(days=7)
                        sub_24h = sum(
                            1 for a in all_acts
                            if a.get("submitted_at") is not None and a["submitted_at"] >= day_ago
                        )
                        sub_7d = sum(
                            1 for a in all_acts
                            if a.get("submitted_at") is not None and a["submitted_at"] >= week_ago
                        )
                        cap_hit = (
                            (fn == "github_awesome" and sub_24h >= 3)
                            or (fn == "syndication_reclaim" and sub_24h >= 2)
                            or (fn == "dataset_magnet" and sub_7d >= 1)
                        )
                        if cap_hit:
                            output = {"skipped": True, "reason": f"forge_rate_cap_reached:{fn}"}
                        else:
                            cycle = await _start_tracked_cycle(
                                channel="offpage_seo",
                                entity_type="backlink_action",
                                entity_id=str(aid),
                                aimed_result={"funnel": fn, "live_backlink": True},
                            )
                            exec_res = await self._container.backlinks.execute_action(
                                aid,
                                actor_id="agent:forge",
                                actor_scopes={"worker"},
                                correlation_id=f"task-{task_id}",
                            )
                            output = {"funnel": fn, "execution": exec_res}
                            if self._closed_loop is not None and cycle and cycle.get("id") and isinstance(exec_res, dict):
                                st = str(exec_res.get("status") or "")
                                await self._closed_loop.record_gained_result(
                                    int(cycle["id"]),
                                    gained_result={
                                        "status": st,
                                        "result_url": exec_res.get("result_url"),
                                        "needs_human_reason": exec_res.get("needs_human_reason"),
                                    },
                                    needs_human_browser=(st == "needs_human_action"),
                                    immediate_failure=(st in {"failed", "rejected"}),
                                    delayed_days=3 if st in {"submitted", "verified_live"} else None,
                                )
                else:
                    async with self._uow_factory() as uow:
                        audits = await uow.seo_audits.list_filtered(has_critical=True, limit=3)
                    proposals: list[dict[str, Any]] = []
                    for au in audits:
                        try:
                            pr_prop = await executor.execute(
                                "forge",
                                "propose_seo_fix_pr",
                                {"audit_id": int(au["id"]), "dry_run": True},
                                task_id=task_id,
                            )
                            proposals.append({"audit_id": au["id"], "result": pr_prop})
                        except Exception as exc:
                            proposals.append({"audit_id": au["id"], "error": str(exc)[:140]})
                    output = {"bug_autofix_proposals": proposals}

            elif slug == "scout" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                cycle = await _start_tracked_cycle(
                    channel="offpage_seo",
                    entity_type="discovery_batch",
                    entity_id=str(input_data.get("funnel") or "all"),
                    aimed_result={"min_valid_email_rate": 0.5, "min_discovered": 1},
                )
                ctx_res = await executor.execute(
                    "scout",
                    "read_shared_context",
                    {"category": "keyword_opportunity", "limit": 3},
                    task_id=task_id,
                )
                kw_seeds: list[str] = []
                for entry in ctx_res.get("entries", []):
                    try:
                        p_json = json.loads(entry.get("payload_json") or "{}")
                        for kw_item in p_json.get("keywords", [])[:5]:
                            if isinstance(kw_item, dict) and kw_item.get("keyword"):
                                kw_seeds.append(str(kw_item["keyword"]))
                    except (ValueError, TypeError):
                        continue

                q_res = await executor.execute(
                    "scout",
                    "run_discovery_query",
                    {"max_queries": int(input_data.get("max_queries") or 3)},
                    task_id=task_id,
                )
                verif_res = None
                if hasattr(self._container, "email_verification"):
                    verif_res = await executor.execute(
                        "scout",
                        "verify_prospects_batch",
                        {"limit": 15},
                        task_id=task_id,
                    )
                funnel_res = None
                if input_data.get("funnel"):
                    eff_topic = str(
                        input_data.get("seed_topic")
                        or (kw_seeds[0] if kw_seeds else "online converter utilities")
                    )
                    funnel_res = await executor.execute(
                        "scout",
                        "discover_backlink_funnel",
                        {
                            "funnel": str(input_data["funnel"]),
                            "seed_topic": eff_topic,
                            "limit": int(input_data.get("limit") or 5),
                        },
                        task_id=task_id,
                    )
                output = {
                    "seed_keywords_from_context": kw_seeds,
                    "queries": q_res,
                    "email_verification": verif_res,
                    "funnel_discovery": funnel_res,
                }
                if self._closed_loop is not None and cycle and cycle.get("id"):
                    await self._closed_loop.record_gained_result(
                        int(cycle["id"]),
                        gained_result=output,
                    )
                await executor.execute(
                    "scout",
                    "publish_context",
                    {
                        "category": "discovery",
                        "summary": f"Scout completed discovery task #{task_id} (seeds={kw_seeds[:3]}).",
                        "entity_type": "agent_task",
                        "entity_id": task_id,
                        "payload": {
                            "seed_keywords": kw_seeds[:5],
                            "queries": q_res,
                            "verified": verif_res,
                        },
                    },
                    task_id=task_id,
                )

            elif slug == "quill" and self._container is not None:
                if input_data.get("prospect_id"):
                    pid = int(input_data["prospect_id"])
                    cycle = await _start_tracked_cycle(
                        channel="offpage_seo",
                        entity_type="prospect",
                        entity_id=str(pid),
                        aimed_result={"lint_passed": True, "min_reply_rate": 0.10},
                    )
                    output = await self._container.drafts.generate_for_prospect(
                        pid,
                        actor_id="agent:quill",
                        actor_scope="agent:quill",
                        correlation_id=f"task-{task_id}",
                    )
                    if self._closed_loop is not None and cycle and cycle.get("id"):
                        await self._closed_loop.record_gained_result(
                            int(cycle["id"]), gained_result={"draft": output}
                        )
                else:
                    lim = int(input_data.get("limit") or 5)
                    cfg_runtime = await self._container.config.get_runtime_config()
                    async with self._uow_factory() as uow:
                        disc_rows, _ = await uow.prospects.list_filtered(status="discovered", limit=lim * 2)
                        qual_rows, _ = await uow.prospects.list_filtered(status="qualified", limit=lim * 2)
                    candidates = [p for p in [*disc_rows, *qual_rows] if p.get("contact_email")][:lim]
                    drafted_ids: list[int] = []
                    auto_approved_ids: list[int] = []
                    for p in candidates:
                        try:
                            d = await self._container.drafts.create_draft(
                                prospect_id=int(p["id"]),
                                actor_id="agent:quill",
                                actor_scope="agent:quill",
                                correlation_id=f"task-{task_id}",
                            )
                            did = int(d["id"])
                            drafted_ids.append(did)
                            if cfg_runtime.autonomy_tier == AutonomyTier.FULL_AUTOPILOT:
                                try:
                                    await self._container.drafts.approve_draft(
                                        did,
                                        actor_id="agent:quill",
                                        actor_scopes={"worker"},
                                        correlation_id=f"task-{task_id}",
                                    )
                                    auto_approved_ids.append(did)
                                except Exception:
                                    pass
                        except Exception as exc:
                            logger.debug("quill_batch_skip_prospect", prospect_id=p.get("id"), error=str(exc))
                    if auto_approved_ids:
                        try:
                            await self._container.outreach.enqueue_approved_sends(
                                account_label="auto",
                                limit=len(auto_approved_ids),
                                actor_id="agent:quill",
                                actor_scope="worker",
                                correlation_id=f"task-{task_id}",
                            )
                        except Exception as exc:
                            logger.debug("quill_auto_enqueue_skipped", error=str(exc))
                    output = {"drafted_count": len(drafted_ids), "draft_ids": drafted_ids, "auto_approved_ids": auto_approved_ids}

            elif slug == "pulse" and self._container is not None:
                async with self._uow_factory() as uow:
                    active_accts = await uow.workspaces.list_active_syncable()
                outreach_accts = [
                    a for a in active_accts
                    if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                ]
                synced: list[dict[str, Any]] = []
                for acct in outreach_accts:
                    synced.append(
                        await self._container.inbox.sync_account(
                            account_label=acct.label,
                            actor_id="agent:pulse",
                            correlation_id=f"task-{task_id}",
                        )
                    )
                output = {"accounts_synced": len(synced), "results": synced}

            elif slug == "sage" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                seo_res = await self._container.seo_audits.run_batch(
                    limit=int(input_data.get("limit") or 5),
                    force=False,
                    check_internal_links=bool(input_data.get("check_internal_links", True)),
                    fetch_cwv=input_data.get("fetch_cwv"),
                    actor_id="agent:sage",
                    actor_scope="worker",
                    correlation_id=f"task-{task_id}",
                )
                analytics_res = None
                try:
                    analytics_res = await self._container.analytics.sync(
                        days_back=5,
                        inspect_limit=10,
                        force=False,
                        actor_id="agent:sage",
                        actor_scope="worker",
                        correlation_id=f"task-{task_id}",
                    )
                except Exception as exc:
                    analytics_res = {"skipped_or_error": str(exc)[:140]}

                opps_res = await executor.execute("sage", "get_seo_opportunities", {"limit": 10}, task_id=task_id)
                opps = opps_res.get("opportunities") or []
                seed_kws = [
                    str(o["top_query"]).strip()
                    for o in opps
                    if o.get("top_query") and str(o["top_query"]).strip()
                ][:5]
                if not seed_kws and input_data.get("seed_keywords"):
                    seed_kws = [str(s) for s in input_data["seed_keywords"] if s][:5]
                if not seed_kws:
                    seed_kws = ["online converter", "pdf tools", "image converter"]

                kw_res = None
                if seed_kws and hasattr(self._container, "keyword_research"):
                    try:
                        kw_res = await executor.execute(
                            "sage",
                            "research_keywords",
                            {"seed_keywords": seed_kws, "include_serp": True, "limit": 15},
                            task_id=task_id,
                        )
                    except Exception as exc:
                        kw_res = {"skipped_or_error": str(exc)[:140]}

                unindexed_urls = [
                    str(o["page_url"])
                    for o in opps
                    if o.get("page_url") and o.get("index_verdict") in {None, "FAIL", "NEUTRAL"}
                ][:5]
                idx_res = None
                if unindexed_urls and hasattr(self._container, "keyword_research"):
                    try:
                        idx_res = await executor.execute(
                            "sage",
                            "inspect_and_index_urls",
                            {"urls": unindexed_urls, "request_indexing": True},
                            task_id=task_id,
                        )
                    except Exception as exc:
                        idx_res = {"skipped_or_error": str(exc)[:140]}

                # Closed-loop live DB CTR patch on top striking/low-CTR opportunity when configured
                db_patch_res: dict[str, Any] | None = None
                cfg_runtime = await self._container.config.get_runtime_config()
                if (
                    cfg_runtime.autonomy_tier == AutonomyTier.FULL_AUTOPILOT
                    and self._container.toolbox24_db.is_configured
                    and opps
                ):
                    priority_urls = {str(u) for u in (input_data.get("priority_urls") or []) if u}
                    lead_opp = next(
                        (
                            o
                            for o in opps
                            if o.get("page_url") in priority_urls
                            and (o.get("is_low_ctr") or o.get("is_striking_distance"))
                        ),
                        None,
                    ) or next(
                        (o for o in opps if o.get("is_low_ctr") or o.get("is_striking_distance")),
                        None,
                    )
                    if lead_opp and lead_opp.get("page_url"):
                        lead_url = str(lead_opp["page_url"])
                        lead_slug = urlparse(lead_url).path.strip("/") or "home"
                        if lead_slug != "home":
                            cycle = await _start_tracked_cycle(
                                channel="onpage_seo",
                                entity_type="tool_slug",
                                entity_id=lead_slug,
                                aimed_result={"ctr_lift_pct": 1.5, "target_pos_max": 8},
                                page_url=lead_url,
                            )
                            if cycle and not cycle.get("locked") and cycle.get("id"):
                                pretty = lead_slug.replace("-", " ").title()
                                top_q = str(lead_opp.get("top_query") or pretty).strip()
                                new_title = f"{pretty} ({top_q.title()}) - Free Online Tool | ToolBox24"[:65]
                                new_desc = f"Convert with {pretty} instantly using verified ISO formulas, examples, and lookup tables on ToolBox24."[:158]
                                try:
                                    db_patch_res = await executor.execute(
                                        "sage",
                                        "tb24_db_patch_seo",
                                        {
                                            "slug": lead_slug,
                                            "payload": {"meta_title": new_title, "meta_description": new_desc},
                                            "cycle_id": int(cycle["id"]),
                                        },
                                        task_id=task_id,
                                    )
                                    dom_ok = await self._funnel_checker.verify_onpage_live_dom(
                                        lead_url, expected_title=new_title
                                    )
                                    if self._closed_loop is not None:
                                        rev_id = (db_patch_res.get("data") or {}).get("revision_id")
                                        await self._closed_loop.record_gained_result(
                                            int(cycle["id"]),
                                            gained_result={
                                                "applied_live": True,
                                                "revision_id": rev_id,
                                                "patched_meta_title": new_title,
                                                "sentinel_onpage_dom": dom_ok,
                                            },
                                            immediate_failure=not bool(dom_ok.get("ok", True)),
                                        )
                                except Exception as exc:
                                    db_patch_res = {"error": str(exc)[:180]}
                                    if self._closed_loop is not None:
                                        await self._closed_loop.record_gained_result(
                                            int(cycle["id"]),
                                            gained_result=db_patch_res,
                                            drawback={
                                                "reason_code": "db_patch_failed",
                                                "blocking_factor": type(exc).__name__,
                                            },
                                            immediate_failure=True,
                                        )

                output = {
                    "seo_audits": seo_res,
                    "analytics_sync": analytics_res,
                    "keyword_research": kw_res,
                    "indexing": idx_res,
                    "db_patch": db_patch_res,
                }
                top_keywords = (kw_res or {}).get("keywords", [])[:10] if isinstance(kw_res, dict) else []
                if top_keywords:
                    await executor.execute(
                        "sage",
                        "publish_context",
                        {
                            "category": "keyword_opportunity",
                            "summary": f"Sage found {len(top_keywords)} verified keyword opportunities (task #{task_id}).",
                            "payload": {"keywords": top_keywords, "unindexed_submitted": unindexed_urls},
                        },
                        task_id=task_id,
                    )
                await self._shared_context.publish(
                    author_agent_slug="sage",
                    category="authority_metric",
                    summary_text=f"Sage completed SEO/Keyword/Indexing check (task #{task_id}).",
                    payload={"opportunities_count": len(opps), "indexed_urls": unindexed_urls},
                    entity_type="agent_task",
                    entity_id=task_id,
                    importance=7,
                    ttl_hours=48,
                )

            elif slug == "nova" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                async with self._uow_factory() as uow:
                    low_geo_audits = await uow.seo_audits.list_filtered(max_overall=79, limit=int(input_data.get("limit") or 3))
                fixed_pages: list[dict[str, Any]] = []
                cfg_runtime = await self._container.config.get_runtime_config()
                for au in low_geo_audits:
                    p_url = str(au.get("page_url") or "")
                    p_slug = urlparse(p_url).path.strip("/") or "home"
                    if p_slug == "home" or "." in p_slug.rsplit("/", 1)[-1]:
                        continue
                    if (
                        cfg_runtime.autonomy_tier == AutonomyTier.FULL_AUTOPILOT
                        and self._container.toolbox24_db.is_configured
                    ):
                        cycle = await _start_tracked_cycle(
                            channel="onpage_seo",
                            entity_type="tool_slug",
                            entity_id=p_slug,
                            aimed_result={"min_geo_score": 80, "valid_schema": True},
                            page_url=p_url,
                        )
                        if cycle and cycle.get("locked"):
                            continue
                        pretty = p_slug.replace("-", " ").title()
                        schema_obj = {
                            "@context": "https://schema.org",
                            "@type": "WebApplication",
                            "name": pretty,
                            "url": f"https://www.toolbox24.org/{p_slug}",
                            "applicationCategory": "UtilitiesApplication",
                            "operatingSystem": "Any",
                        }
                        try:
                            patch_res = await executor.execute(
                                "nova",
                                "tb24_db_patch_seo",
                                {
                                    "slug": p_slug,
                                    "payload": {"schema_json": schema_obj},
                                    "cycle_id": int(cycle["id"]) if cycle and cycle.get("id") else None,
                                },
                                task_id=task_id,
                            )
                            dom_ok = await self._funnel_checker.verify_onpage_live_dom(p_url)
                            if self._closed_loop is not None and cycle and cycle.get("id"):
                                rev_id = (patch_res.get("data") or {}).get("revision_id")
                                await self._closed_loop.record_gained_result(
                                    int(cycle["id"]),
                                    gained_result={
                                        "applied_live": True,
                                        "revision_id": rev_id,
                                        "sentinel_onpage_dom": dom_ok,
                                    },
                                    immediate_failure=not bool(dom_ok.get("ok", True)),
                                )
                            fixed_pages.append({"slug": p_slug, "patch": patch_res, "dom_ok": dom_ok.get("ok")})
                        except Exception as exc:
                            fixed_pages.append({"slug": p_slug, "error": str(exc)[:140]})
                            if self._closed_loop is not None and cycle and cycle.get("id"):
                                await self._closed_loop.record_gained_result(
                                    int(cycle["id"]),
                                    gained_result={"error": str(exc)[:140]},
                                    drawback={
                                        "reason_code": "nova_db_patch_failed",
                                        "blocking_factor": type(exc).__name__,
                                    },
                                    immediate_failure=True,
                                )
                    else:
                        try:
                            pr_res = await executor.execute(
                                "nova",
                                "propose_seo_fix_pr",
                                {"audit_id": int(au["id"]), "dry_run": True},
                                task_id=task_id,
                            )
                            fixed_pages.append({"slug": p_slug, "pr_proposal": pr_res})
                        except Exception as exc:
                            fixed_pages.append({"slug": p_slug, "error": str(exc)[:140]})

                output = {"geo_checked": len(low_geo_audits), "geo_fixed": fixed_pages}
                if fixed_pages:
                    await executor.execute(
                        "nova",
                        "publish_context",
                        {
                            "category": "link_target_boost",
                            "summary": f"Nova upgraded GEO/schema on {len(fixed_pages)} page(s); prioritize backlinks.",
                            "payload": {"pages": fixed_pages},
                        },
                        task_id=task_id,
                    )

            async with self._uow_factory() as uow:
                updated = await uow.agents.update_task_status(
                    task_id,
                    status="completed",
                    output_json=json.dumps(output, default=str, ensure_ascii=False)[:8000],
                )
                await uow.commit()
            return updated or {"id": task_id, "status": "completed"}
        except (
            QuietHoursError,
            BrowserBusyHumanError,
            TabBudgetExhaustedError,
            ProxyUnreachableError,
            LlmUnavailableError,
        ) as exc:
            async with self._uow_factory() as uow:
                await uow.agents.update_task_status(
                    task_id, status="queued", error_message=f"Deferred: {exc}"[:500]
                )
                await uow.commit()
            raise
        except Exception as exc:
            if self._closed_loop is not None and active_cycle_id is not None:
                try:
                    await self._closed_loop.record_gained_result(
                        active_cycle_id,
                        gained_result={"error": str(exc)[:240]},
                        drawback={
                            "reason_code": "task_execution_error",
                            "blocking_factor": type(exc).__name__,
                        },
                        immediate_failure=True,
                    )
                except Exception:
                    pass
            async with self._uow_factory() as uow:
                await uow.agents.update_task_status(
                    task_id, status="failed", error_message=str(exc)[:500]
                )
                await uow.commit()
            raise
        finally:
            await self._shared_context.set_agent_status(slug, status="idle", current_activity=None)
