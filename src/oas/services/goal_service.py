"""Daily & Weekly Growth Goals Engine with metric resolvers and recurring rollovers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from oas.config import Settings
from oas.db.models import GrowthGoal, utcnow
from oas.db.uow import AsyncUnitOfWork, UoWFactory
from oas.domain.enums import (
    GoalCadence,
    GoalStatus,
    GoalType,
    ReplyClassification,
    WorkspaceBindingType,
)
from oas.domain.errors import NotFoundError, ValidationError
from oas.infra.workspace_ops_sync import WorkspaceOpsSyncClient
from oas.observability import get_logger
from oas.services.workspace_service import WorkspaceService

if TYPE_CHECKING:
    from oas.services.analytics_service import AnalyticsService

logger = get_logger(__name__)

AUTOMATED_METRIC_KEYS = frozenset(
    {
        "gsc.clicks_daily",
        "gsc.clicks_7d",
        "gsc.impressions_7d",
        "gsc.indexed_pages",
        "ga4.sessions_daily",
        "ga4.engaged_sessions_7d",
        "ga4.active_users_28d",
        "ga4_active_users_28d",
        "outreach.sent_24h",
        "outreach.replies_7d",
        "outreach.wins_30d",
        "engineering.bugs_resolved_7d",
        "engineering.prs_merged_7d",
        "backlinks.submitted_7d",
        "backlinks.verified_live_30d",
        "backlinks_submitted_weekly",
        "backlinks_verified_live_monthly",
    }
)

_MAU_METRIC_KEYS: tuple[str, ...] = ("ga4.active_users_28d", "ga4_active_users_28d")
NORTH_STAR_TARGET_MAU = 100_000.0
NORTH_STAR_SPRINT_DAYS = 60


def compute_sprint_pacing(
    goal: dict[str, Any] | None,
    *,
    current_mau: float,
    today_local: date,
) -> dict[str, Any]:
    """Compute safe, zero-division-proof 60-day sprint pacing metrics toward 100k MAU."""
    target_val = float(goal.get("target_value") or NORTH_STAR_TARGET_MAU) if goal else NORTH_STAR_TARGET_MAU
    p_start = goal.get("period_start") if goal else None
    p_end = goal.get("period_end") if goal else None
    if isinstance(p_start, str):
        p_start = date.fromisoformat(p_start)
    if isinstance(p_end, str):
        p_end = date.fromisoformat(p_end)

    if not isinstance(p_start, date) or not isinstance(p_end, date):
        p_start = today_local
        p_end = today_local + timedelta(days=NORTH_STAR_SPRINT_DAYS)

    total_days = max(1, (p_end - p_start).days)
    raw_elapsed = (today_local - p_start).days
    elapsed_days = max(0, min(total_days, raw_elapsed))
    raw_remaining = (p_end - today_local).days
    sprint_expired = raw_remaining <= 0
    days_remaining = max(1, raw_remaining) if not sprint_expired else 0

    remaining_users = max(0.0, target_val - max(0.0, float(current_mau)))
    daily_pace_gap = (
        0.0
        if remaining_users <= 0.0
        else round(remaining_users / float(max(1, days_remaining)), 1)
    )

    if elapsed_days < 7:
        week_phase = "week_1_hygiene_and_ctr"
    elif elapsed_days < 21:
        week_phase = "week_2_3_geo_and_drops"
    else:
        week_phase = "week_4_8_scale_winners"

    return {
        "north_star_goal_id": int(goal["id"]) if goal and goal.get("id") is not None else None,
        "north_star_status": str(goal.get("status") or "active") if goal else "unseeded",
        "target_mau": int(target_val),
        "current_mau": int(max(0.0, float(current_mau))),
        "period_start": p_start.isoformat(),
        "period_end": p_end.isoformat(),
        "elapsed_days": elapsed_days,
        "days_remaining": days_remaining,
        "sprint_expired": sprint_expired,
        "daily_pace_gap_to_100k": daily_pace_gap,
        "week_phase": week_phase,
    }


def compute_period_bounds(
    cadence: GoalCadence,
    *,
    today_local: date,
    period_start: date | None = None,
    period_end: date | None = None,
) -> tuple[date, date]:
    """Compute inclusive (period_start, period_end) in OAS_GOAL_TIMEZONE."""
    if period_start is not None and period_end is not None:
        if period_end < period_start:
            raise ValidationError("period_end must be >= period_start")
        return period_start, period_end
    if cadence == GoalCadence.DAILY:
        d = period_start or today_local
        return d, period_end or d
    if cadence == GoalCadence.WEEKLY:
        anchor = period_start or today_local
        monday = anchor - timedelta(days=anchor.weekday())
        sunday = period_end or (monday + timedelta(days=6))
        return monday, sunday
    start = period_start or today_local
    end = period_end or (start + timedelta(days=30))
    return start, end


class GoalService:
    """Manage daily/weekly/milestone goals, automated evaluation, and recurring rollover."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        workspace_service: WorkspaceService | None = None,
        ops_sync_client: WorkspaceOpsSyncClient | None = None,
        analytics_service: AnalyticsService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._workspaces = workspace_service
        self._ops_sync = ops_sync_client
        self._analytics = analytics_service

    def _goal_tz(self) -> ZoneInfo:
        return ZoneInfo(self._settings.goal_timezone)

    def _today_local(self, now_utc: datetime | None = None) -> date:
        dt = now_utc.replace(tzinfo=UTC) if now_utc and now_utc.tzinfo is None else (now_utc or datetime.now(UTC))
        return dt.astimezone(self._goal_tz()).date()

    async def list_goals(
        self,
        *,
        cadence: str = "all",
        status: str = "all",
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.goals.list_filtered(
                cadence=cadence, status=status, limit=limit, offset=offset
            )

    async def get_goal(self, goal_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            goal = await uow.goals.get_by_id(goal_id)
            if goal is None:
                raise NotFoundError(f"Goal #{goal_id} not found")
            return goal

    async def _resolve_metric_value(
        self,
        uow: AsyncUnitOfWork,
        *,
        metric_key: str,
        period_end: date,
    ) -> float:
        gsc_binding = await uow.sync_bindings.get_by_type(WorkspaceBindingType.GSC_SITE.value)
        ga4_binding = await uow.sync_bindings.get_by_type(WorkspaceBindingType.GA4_PROPERTY.value)
        pref_gsc = (
            str(gsc_binding["external_id"]).strip()
            if gsc_binding and gsc_binding.get("external_id")
            else self._settings.gsc_site_url
        ) or None
        pref_ga4 = (
            str(ga4_binding["external_id"]).strip().removeprefix("properties/")
            if ga4_binding and ga4_binding.get("external_id")
            else (self._settings.ga4_property_id or None)
        )
        gsc_prop = pref_gsc if pref_gsc and await uow.analytics.get_max_gsc_date(property_key=pref_gsc) else None
        ga4_prop = pref_ga4 if pref_ga4 and await uow.analytics.get_max_ga4_date(property_key=pref_ga4) else None

        max_gsc = await uow.analytics.get_max_gsc_date(property_key=gsc_prop)
        max_ga4 = await uow.analytics.get_max_ga4_date(property_key=ga4_prop)
        now_utc = utcnow()

        if metric_key == "gsc.clicks_daily":
            # Anchor to max_gsc_date when period_end is ahead of GSC's 2-3d lag
            anchor = min(period_end, max_gsc) if max_gsc is not None else period_end
            return await uow.analytics.get_daily_value_for_source(
                source="gsc", target_date=anchor, property_key=gsc_prop
            )
        if metric_key in {"gsc.clicks_7d", "gsc.impressions_7d", "gsc.indexed_pages"}:
            anchor = min(period_end, max_gsc) if max_gsc is not None else period_end
            sums = await uow.analytics.get_trailing_7d_gsc_sums(
                anchor_date=anchor, property_key=gsc_prop
            )
            if metric_key == "gsc.clicks_7d":
                return float(sums["clicks"])
            if metric_key == "gsc.impressions_7d":
                return float(sums["impressions"])
            if sums["indexed_pages"] > 0:
                return float(sums["indexed_pages"])
            return float(await uow.analytics.count_inspected_passed_pages(gsc_site_url=gsc_prop))

        if metric_key == "ga4.sessions_daily":
            anchor = min(period_end, max_ga4) if max_ga4 is not None else period_end
            return await uow.analytics.get_daily_value_for_source(
                source="ga4", target_date=anchor, property_key=ga4_prop
            )
        if metric_key == "ga4.engaged_sessions_7d":
            anchor = min(period_end, max_ga4) if max_ga4 is not None else period_end
            return float(
                await uow.analytics.get_trailing_7d_ga4_engaged(
                    anchor_date=anchor, property_key=ga4_prop
                )
            )
        if metric_key in _MAU_METRIC_KEYS:
            mau_info = await uow.analytics.get_rolling_28d_mau(ga4_property_id=ga4_prop)
            return float(mau_info["mau_28d"])

        if metric_key == "outreach.sent_24h":
            return float(await uow.outreach.count_sent_since(since=now_utc - timedelta(hours=24)))
        if metric_key == "outreach.replies_7d":
            return float(await uow.replies.count_since(now_utc - timedelta(days=7)))
        if metric_key == "outreach.wins_30d":
            return float(
                await uow.replies.count_since(
                    now_utc - timedelta(days=30),
                    classification=ReplyClassification.POSITIVE.value,
                )
            )

        if metric_key == "engineering.bugs_resolved_7d":
            return float(await uow.bugs.count_resolved_since(now_utc - timedelta(days=7)))
        if metric_key == "engineering.prs_merged_7d":
            return float(await uow.prs.count_merged_since(now_utc - timedelta(days=7)))
        if metric_key in {"backlinks.submitted_7d", "backlinks_submitted_weekly"}:
            return float(await uow.backlinks.count_submitted_since(since=now_utc - timedelta(days=7)))
        if metric_key in {"backlinks.verified_live_30d", "backlinks_verified_live_monthly"}:
            sb = await uow.backlinks.get_scoreboard_metrics(now=now_utc)
            w30 = (sb.get("windows") or {}).get("30d") or {}
            return float(w30.get("verified_live") or 0)

        return 0.0

    async def create_goal(
        self,
        *,
        title: str,
        description: str | None = None,
        cadence: GoalCadence = GoalCadence.WEEKLY,
        goal_type: GoalType = GoalType.MANUAL,
        metric_key: str | None = None,
        target_value: float = 1.0,
        current_value: float = 0.0,
        unit: str = "count",
        is_recurring: bool = False,
        period_start: date | None = None,
        period_end: date | None = None,
        linked_entity_type: str | None = None,
        linked_entity_id: int | None = None,
        actor_id: str = "owner",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "goal-create",
    ) -> dict[str, Any]:
        if target_value <= 0:
            raise ValidationError("target_value must be > 0")
        clean_title = title.strip()
        if not clean_title:
            raise ValidationError("Goal title must not be empty")
        if goal_type == GoalType.AUTOMATED_METRIC:
            if not metric_key or metric_key not in AUTOMATED_METRIC_KEYS:
                raise ValidationError(
                    f"Unknown or missing metric_key '{metric_key}'. Allowed: {sorted(AUTOMATED_METRIC_KEYS)}"
                )

        p_start, p_end = compute_period_bounds(
            cadence,
            today_local=self._today_local(),
            period_start=period_start,
            period_end=period_end,
        )

        async with self._uow_factory() as uow:
            init_val = float(current_value)
            auto_at: datetime | None = None
            status = GoalStatus.ACTIVE.value
            if goal_type == GoalType.AUTOMATED_METRIC and metric_key:
                init_val = await self._resolve_metric_value(
                    uow, metric_key=metric_key, period_end=p_end
                )
                auto_at = utcnow()
                if init_val >= target_value:
                    status = GoalStatus.ACHIEVED.value

            created = await uow.goals.create(
                GrowthGoal(
                    title=clean_title[:255],
                    description=description,
                    cadence=cadence.value,
                    goal_type=goal_type.value,
                    metric_key=metric_key,
                    target_value=float(target_value),
                    current_value=init_val,
                    unit=unit.strip() or "count",
                    status=status,
                    is_recurring=is_recurring,
                    period_start=p_start,
                    period_end=p_end,
                    linked_entity_type=linked_entity_type,
                    linked_entity_id=linked_entity_id,
                    auto_evaluated_at=auto_at,
                    created_by=actor_id[:120],
                )
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="goal.created",
                entity_type="growth_goal",
                entity_id=created["id"],
                after=created,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "goal.updated", "payload": created})
        return created

    async def update_goal(
        self,
        goal_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        allowed_fields = {
            "title",
            "description",
            "target_value",
            "current_value",
            "unit",
            "status",
            "is_recurring",
            "period_start",
            "period_end",
            "linked_entity_type",
            "linked_entity_id",
        }
        clean_updates = {k: v for k, v in updates.items() if k in allowed_fields}
        if "target_value" in clean_updates and float(clean_updates["target_value"]) <= 0:
            raise ValidationError("target_value must be > 0")
        if "status" in clean_updates:
            GoalStatus(str(clean_updates["status"]))

        async with self._uow_factory() as uow:
            existing = await uow.goals.get_by_id(goal_id)
            if existing is None:
                raise NotFoundError(f"Goal #{goal_id} not found")

            # Auto-achieve if manual update hits target and status was active
            if (
                "status" not in clean_updates
                and existing["status"] == GoalStatus.ACTIVE.value
                and "current_value" in clean_updates
            ):
                target = float(clean_updates.get("target_value", existing["target_value"]))
                if float(clean_updates["current_value"]) >= target:
                    clean_updates["status"] = GoalStatus.ACHIEVED.value

            updated = await uow.goals.update_fields(goal_id, **clean_updates)
            assert updated is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="goal.updated",
                entity_type="growth_goal",
                entity_id=goal_id,
                before=existing,
                after=updated,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "goal.updated", "payload": updated})
        return updated

    async def delete_goal(
        self,
        goal_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            existing = await uow.goals.get_by_id(goal_id)
            if existing is None:
                raise NotFoundError(f"Goal #{goal_id} not found")
            calendar_event_id = existing.get("calendar_event_id")
            binding = await uow.sync_bindings.get_by_type("calendar_goals")
            await uow.goals.delete_by_id(goal_id)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="goal.deleted",
                entity_type="growth_goal",
                entity_id=goal_id,
                before=existing,
            )
            await uow.outbox.emit(
                "ws.broadcast", {"type": "goal.deleted", "payload": {"id": goal_id}}
            )

        # Best-effort Calendar cleanup so deleted goals do not leave orphaned blocks
        calendar_deleted = False
        if calendar_event_id and self._ops_sync is not None and self._workspaces is not None:
            cal_id = (
                str(binding["external_id"])
                if binding and binding.get("external_id")
                else self._settings.google_calendar_id
            )
            if cal_id:
                try:
                    acct_id = (
                        int(binding["workspace_account_id"])
                        if binding
                        else await self._workspaces.resolve_ops_account_id()
                    )
                    calendar_deleted = await self._ops_sync.delete_goal_calendar_event(
                        account_id=acct_id,
                        calendar_id=cal_id,
                        event_id=str(calendar_event_id),
                    )
                except Exception as exc:
                    logger.warning(
                        "goal_calendar_cleanup_failed",
                        goal_id=goal_id,
                        calendar_event_id=calendar_event_id,
                        error=str(exc),
                    )

        return {"deleted": True, "id": goal_id, "calendar_event_deleted": calendar_deleted}

    async def evaluate_and_rollover(
        self,
        *,
        now_utc: datetime | None = None,
        actor_id: str = "system:goals",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "goals-eval",
    ) -> dict[str, Any]:
        """Evaluate active goals against live metrics, finalize expired goals, and rollover recurring ones."""
        today_local = self._today_local(now_utc)
        evaluated = 0
        achieved = 0
        missed = 0
        rolled_over: list[dict[str, Any]] = []

        async with self._uow_factory() as uow:
            active_goals = await uow.goals.list_active_goals()
            for goal in active_goals:
                gid = int(goal["id"])
                curr_val = float(goal["current_value"])
                target_val = float(goal["target_value"])
                updates: dict[str, Any] = {}

                if goal["goal_type"] == GoalType.AUTOMATED_METRIC.value and goal.get("metric_key"):
                    curr_val = await self._resolve_metric_value(
                        uow,
                        metric_key=str(goal["metric_key"]),
                        period_end=goal["period_end"],
                    )
                    updates["current_value"] = curr_val
                    updates["auto_evaluated_at"] = utcnow()
                elif goal.get("linked_entity_type") == "bug_report" and goal.get("linked_entity_id"):
                    bug = await uow.bugs.get_by_id(int(goal["linked_entity_id"]))
                    if bug and bug["status"] == "resolved":
                        curr_val = target_val
                        updates["current_value"] = curr_val
                        updates["auto_evaluated_at"] = utcnow()
                elif goal.get("linked_entity_type") == "codebase_pr" and goal.get("linked_entity_id"):
                    pr = await uow.prs.get_by_id(int(goal["linked_entity_id"]))
                    if pr and pr["status"] == "merged":
                        curr_val = target_val
                        updates["current_value"] = curr_val
                        updates["auto_evaluated_at"] = utcnow()

                new_status = GoalStatus.ACTIVE.value
                expired = today_local > goal["period_end"]
                if curr_val >= target_val:
                    new_status = GoalStatus.ACHIEVED.value
                    achieved += 1
                elif expired:
                    new_status = GoalStatus.MISSED.value
                    missed += 1

                updates["status"] = new_status
                await uow.goals.update_fields(gid, **updates)
                evaluated += 1

                if expired and goal["is_recurring"] and goal["cadence"] in {
                    GoalCadence.DAILY.value,
                    GoalCadence.WEEKLY.value,
                }:
                    cadence_enum = GoalCadence(goal["cadence"])
                    next_start, next_end = compute_period_bounds(
                        cadence_enum, today_local=today_local
                    )
                    already = await uow.goals.exists_recurring_for_period(
                        title=str(goal["title"]),
                        cadence=cadence_enum.value,
                        metric_key=goal.get("metric_key"),
                        period_start=next_start,
                    )
                    if not already:
                        next_curr = 0.0
                        next_auto_at: datetime | None = None
                        next_status = GoalStatus.ACTIVE.value
                        if (
                            goal["goal_type"] == GoalType.AUTOMATED_METRIC.value
                            and goal.get("metric_key")
                        ):
                            next_curr = await self._resolve_metric_value(
                                uow,
                                metric_key=str(goal["metric_key"]),
                                period_end=next_end,
                            )
                            next_auto_at = utcnow()
                            if next_curr >= target_val:
                                next_status = GoalStatus.ACHIEVED.value

                        created_next = await uow.goals.create(
                            GrowthGoal(
                                title=str(goal["title"]),
                                description=goal.get("description"),
                                cadence=cadence_enum.value,
                                goal_type=str(goal["goal_type"]),
                                metric_key=goal.get("metric_key"),
                                target_value=target_val,
                                current_value=next_curr,
                                unit=str(goal["unit"]),
                                status=next_status,
                                is_recurring=True,
                                period_start=next_start,
                                period_end=next_end,
                                auto_evaluated_at=next_auto_at,
                                created_by=str(goal["created_by"]),
                            )
                        )
                        rolled_over.append(created_next)

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="goals.evaluated",
                entity_type="growth_goal",
                entity_id="batch",
                after={
                    "today_local": today_local.isoformat(),
                    "evaluated": evaluated,
                    "achieved": achieved,
                    "missed": missed,
                    "rolled_over": len(rolled_over),
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {
                    "type": "goals.evaluated",
                    "payload": {
                        "evaluated": evaluated,
                        "achieved": achieved,
                        "missed": missed,
                        "rolled_over": len(rolled_over),
                    },
                },
            )

        pr_lift_eval: dict[str, Any] | None = None
        if self._analytics is not None:
            pr_lift_eval = await self._analytics.evaluate_post_merge_lift(
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )

        return {
            "today_local": today_local.isoformat(),
            "timezone": self._settings.goal_timezone,
            "evaluated": evaluated,
            "achieved": achieved,
            "missed": missed,
            "rolled_over": rolled_over,
            "pr_lift": pr_lift_eval,
        }

    async def ensure_north_star_sprint_goal(self) -> dict[str, Any]:
        """
        Idempotently seed the 60-day 100,000 MAU milestone goal if no
        ga4.active_users_28d / ga4_active_users_28d goal exists in any status.
        """
        today_local = self._today_local()
        async with self._uow_factory() as uow:
            existing = await uow.goals.get_by_metric_keys(_MAU_METRIC_KEYS)
            if existing is not None:
                return existing

            curr_mau = await self._resolve_metric_value(
                uow, metric_key="ga4.active_users_28d", period_end=today_local
            )
            created = await uow.goals.create(
                GrowthGoal(
                    title="60-Day North-Star Sprint: 100,000 MAU",
                    description=(
                        "Grow deduplicated GA4 28-day active users (ga4.active_users_28d) "
                        "to 100,000 inside 60 days via high-velocity direct distribution + SEO/GEO."
                    ),
                    cadence=GoalCadence.MILESTONE.value,
                    goal_type=GoalType.AUTOMATED_METRIC.value,
                    metric_key="ga4.active_users_28d",
                    target_value=NORTH_STAR_TARGET_MAU,
                    current_value=curr_mau,
                    unit="users",
                    status=(
                        GoalStatus.ACHIEVED.value
                        if curr_mau >= NORTH_STAR_TARGET_MAU
                        else GoalStatus.ACTIVE.value
                    ),
                    is_recurring=False,
                    period_start=today_local,
                    period_end=today_local + timedelta(days=NORTH_STAR_SPRINT_DAYS),
                    auto_evaluated_at=utcnow(),
                    created_by="atlas:growth_ceo",
                )
            )
            await uow.commit()
            return created
