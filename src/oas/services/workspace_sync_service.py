"""Google Workspace Ops Mirror Service (Calendar Goals + 4-Tab Master Google Sheet)."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from typing import Any

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_SCOPE,
    SHEETS_READONLY_SCOPE,
    SHEETS_SCOPE,
    AccountRole,
    GoalStatus,
    WorkspaceBindingType,
)
from oas.domain.errors import NotFoundError, PolicyDeniedError, ValidationError
from oas.infra.workspace_ops_sync import WorkspaceOpsSyncClient
from oas.services.sync_guard import SyncGuard, SyncOutcome
from oas.services.workspace_service import WorkspaceService


class WorkspaceSyncService:
    """Manages Workspace Calendar/Sheet bindings and executes idempotent one-way mirrors."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        workspace_service: WorkspaceService,
        ops_sync: WorkspaceOpsSyncClient,
        sync_guard: SyncGuard | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._workspaces = workspace_service
        self._ops_sync = ops_sync
        self._sync_guard = sync_guard

    async def get_sync_status(self) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            bindings = await uow.sync_bindings.list_all()
            accounts = await uow.workspaces.list_all()

        ops_accounts = []
        for acct in accounts:
            if acct.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                scopes = set(json.loads(acct.scopes_json))
                ops_accounts.append(
                    {
                        "id": acct.id,
                        "label": acct.label,
                        "email_address": acct.email_address,
                        "account_role": acct.account_role,
                        "status": acct.status,
                        "has_calendar_events": (
                            CALENDAR_EVENTS_SCOPE in scopes or CALENDAR_SCOPE in scopes
                        ),
                        "has_calendar_create": CALENDAR_SCOPE in scopes,
                        "has_sheets_write": SHEETS_SCOPE in scopes,
                    }
                )

        parsed_bindings = []
        for b in bindings:
            try:
                cfg = json.loads(b.get("config_json") or "{}")
            except ValueError:
                cfg = {}
            parsed_bindings.append({**b, "config": cfg})

        return {
            "bindings": parsed_bindings,
            "env_defaults": {
                "google_calendar_id": self._settings.google_calendar_id,
                "google_sheet_id": self._settings.google_sheet_id,
            },
            "ops_accounts": ops_accounts,
        }

    async def discover_resources(self, *, account_id: int | None = None) -> dict[str, Any]:
        """Discover accessible Google Calendars and Spreadsheets for Workspace Ops binding UI."""
        acct_id = await self._workspaces.resolve_ops_account_id(preferred_account_id=account_id)
        calendars: list[dict[str, Any]] = []
        spreadsheets: list[dict[str, str]] = []
        errors: dict[str, str] = {}

        try:
            calendars = await self._ops_sync.list_calendars(account_id=acct_id)
        except Exception as exc:
            errors["calendars"] = str(exc)
        try:
            spreadsheets = await self._ops_sync.list_spreadsheets(account_id=acct_id)
        except Exception as exc:
            errors["spreadsheets"] = str(exc)

        return {
            "account_id": acct_id,
            "calendars": calendars,
            "spreadsheets": spreadsheets,
            "errors": errors,
        }

    async def upsert_binding(
        self,
        *,
        binding_type: WorkspaceBindingType,
        workspace_account_id: int,
        external_id: str,
        property_key: str | None = "default",
        is_primary: bool = True,
        config: dict[str, Any] | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        clean_ext = external_id.strip()
        if not clean_ext:
            raise ValidationError("external_id must not be empty")
        clean_prop = (property_key or "").strip() or "default"

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(workspace_account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{workspace_account_id} not found")
            if acct.account_role not in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                raise PolicyDeniedError(
                    "ACCOUNT_ROLE_FORBIDDEN",
                    f"Account '{acct.label}' has role '{acct.account_role}'; Workspace Sync requires 'workspace_ops' or 'both'",
                )
            binding = await uow.sync_bindings.upsert_binding(
                binding_type=binding_type.value,
                workspace_account_id=workspace_account_id,
                external_id=clean_ext,
                property_key=clean_prop,
                is_primary=is_primary,
                config=config,
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace_sync.binding_updated",
                entity_type="workspace_sync_binding",
                entity_id=binding["id"],
                after=binding,
            )
        return binding

    async def delete_binding(
        self,
        binding_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Remove a saved workspace sync binding by ID."""
        async with self._uow_factory() as uow:
            before = await uow.sync_bindings.get_by_id(binding_id)
            if before is None:
                raise NotFoundError(f"Workspace sync binding #{binding_id} not found")
            deleted = await uow.sync_bindings.delete_by_id(binding_id)
            if deleted:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="workspace_sync.binding_deleted",
                    entity_type="workspace_sync_binding",
                    entity_id=binding_id,
                    before=before,
                )
        return {"deleted": deleted, "id": binding_id}

    async def create_calendar(
        self,
        *,
        summary: str = "Toolbox24 Growth OS Goals",
        time_zone: str = "UTC",
        account_id: int | None = None,
        bind: bool = True,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Create a new Google Calendar via API and optionally bind it as the Goals Calendar."""
        acct_id = await self._workspaces.resolve_ops_account_id(
            preferred_account_id=account_id,
            required_scopes={CALENDAR_SCOPE},
        )
        cal = await self._ops_sync.create_calendar(
            account_id=acct_id,
            summary=summary,
            time_zone=time_zone,
        )
        binding: dict[str, Any] | None = None
        if bind and cal.get("id"):
            binding = await self.upsert_binding(
                binding_type=WorkspaceBindingType.CALENDAR_GOALS,
                workspace_account_id=acct_id,
                external_id=str(cal["id"]),
                config={"summary": cal["summary"], "time_zone": cal["time_zone"]},
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
        async with self._uow_factory() as uow:
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace_sync.calendar_created",
                entity_type="workspace_sync_binding",
                entity_id=int(binding["id"]) if binding else str(cal.get("id") or "calendar"),
                after={"account_id": acct_id, "calendar": cal},
            )
        return {"account_id": acct_id, "calendar": cal, "binding": binding}

    async def create_spreadsheet(
        self,
        *,
        title: str = "Toolbox24 Growth OS Master",
        account_id: int | None = None,
        bind: bool = True,
        sync_immediately: bool = True,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Create a new Master Google Sheet with 4 Growth OS tabs and optionally bind/sync it."""
        acct_id = await self._workspaces.resolve_ops_account_id(
            preferred_account_id=account_id,
            required_scopes={SHEETS_SCOPE},
        )
        sheet = await self._ops_sync.create_spreadsheet(
            account_id=acct_id,
            title=title,
        )
        binding: dict[str, Any] | None = None
        if bind and sheet.get("id"):
            binding = await self.upsert_binding(
                binding_type=WorkspaceBindingType.SHEET_MASTER,
                workspace_account_id=acct_id,
                external_id=str(sheet["id"]),
                config={
                    "title": sheet["name"],
                    "url": sheet.get("url", ""),
                    "tabs": {
                        "daily_kpis": "Daily_KPIs",
                        "goals_board": "Goals_Board",
                        "bug_reports": "Bug_Reports",
                        "codebase_prs": "Codebase_PRs",
                    },
                },
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
        async with self._uow_factory() as uow:
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace_sync.sheet_created",
                entity_type="workspace_sync_binding",
                entity_id=int(binding["id"]) if binding else str(sheet.get("id") or "sheet"),
                after={"account_id": acct_id, "spreadsheet": sheet},
            )
        sync_result: dict[str, Any] | None = None
        if bind and sync_immediately and sheet.get("id"):
            sync_result = await self.sync_ops(
                calendar=False,
                sheets=True,
                account_id=acct_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
        return {
            "account_id": acct_id,
            "spreadsheet": sheet,
            "binding": binding,
            "sync": sync_result,
        }

    async def reconcile_goals_from_sheet(
        self,
        *,
        property_key: str | None = None,
        account_id: int | None = None,
        account_label: str | None = None,
        actor_id: str = "system",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "goals-reconcile",
    ) -> dict[str, Any]:
        """
        Opt-in bidirectional reconciler reading Target & Status edits from Goals_Board.

        Locates ID, Target, and Status columns dynamically from the header row,
        skips already-finalized goals (achieved/missed), and applies 3-way conflict
        detection (DB wins on concurrent edits) with full audit logging.
        """
        async with self._uow_factory() as uow:
            sheet_binding = await uow.sync_bindings.get_by_type(
                WorkspaceBindingType.SHEET_MASTER.value, property_key=property_key
            )
        sheet_id = (
            str(sheet_binding["external_id"])
            if sheet_binding
            else self._settings.google_sheet_id
        )
        if not sheet_id:
            return {
                "skipped": True,
                "reason": "No Master Google Sheet bound",
                "reconciled": [],
                "conflicts": [],
            }

        sheet_acct_id = await self._workspaces.resolve_ops_account_id(
            preferred_account_id=(
                account_id
                if account_id is not None
                else (int(sheet_binding["workspace_account_id"]) if sheet_binding else None)
            ),
            preferred_account_label=account_label,
            required_scopes={SHEETS_READONLY_SCOPE},
        )
        cfg: dict[str, Any] = {}
        if sheet_binding and sheet_binding.get("config_json"):
            try:
                parsed_cfg = json.loads(str(sheet_binding["config_json"]))
                if isinstance(parsed_cfg, dict):
                    cfg = parsed_cfg
            except ValueError:
                cfg = {}
        raw_tabs = cfg.get("tabs")
        tab_names: dict[str, Any] = raw_tabs if isinstance(raw_tabs, dict) else {}
        goals_tab = str(tab_names.get("goals_board") or "Goals_Board")
        raw_snapshot = cfg.get("goals_board_snapshot")
        snapshot: dict[str, dict[str, Any]] = (
            raw_snapshot if isinstance(raw_snapshot, dict) else {}
        )

        rows = await self._ops_sync.read_sheet_tab(
            account_id=sheet_acct_id,
            spreadsheet_id=sheet_id,
            tab_name=goals_tab,
        )
        if len(rows) < 2:
            return {
                "skipped": False,
                "spreadsheet_id": sheet_id,
                "tab": goals_tab,
                "reconciled": [],
                "conflicts": [],
                "skipped_finalized": 0,
            }

        headers = [str(h).strip().lower() for h in rows[0]]
        col_idx: dict[str, int] = {}
        for idx, h in enumerate(headers):
            if h in {"id", "target", "status"} and h not in col_idx:
                col_idx[h] = idx
        if not {"id", "target", "status"}.issubset(col_idx.keys()):
            return {
                "skipped": True,
                "reason": f"Missing required header columns (ID, Target, Status) in '{goals_tab}'",
                "headers_found": rows[0],
                "reconciled": [],
                "conflicts": [],
            }

        id_col = col_idx["id"]
        target_col = col_idx["target"]
        status_col = col_idx["status"]

        reconciled: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        skipped_finalized = 0
        valid_statuses = {s.value for s in GoalStatus}

        async with self._uow_factory() as uow:
            for row in rows[1:]:
                if len(row) <= id_col:
                    continue
                try:
                    goal_id = int(float(str(row[id_col]).strip()))
                except (ValueError, TypeError):
                    continue

                goal = await uow.goals.get_by_id(goal_id)
                if goal is None:
                    continue
                if goal["status"] in {GoalStatus.ACHIEVED.value, GoalStatus.MISSED.value}:
                    skipped_finalized += 1
                    continue

                raw_target = row[target_col] if len(row) > target_col else None
                raw_status = row[status_col] if len(row) > status_col else None

                sheet_target: float | None = None
                if raw_target is not None and str(raw_target).strip() != "":
                    try:
                        parsed_t = float(str(raw_target).strip())
                        if parsed_t > 0:
                            sheet_target = parsed_t
                    except ValueError:
                        sheet_target = None

                sheet_status: str | None = None
                if raw_status is not None and str(raw_status).strip() != "":
                    cand_s = str(raw_status).strip().lower()
                    if cand_s in valid_statuses:
                        sheet_status = cand_s

                db_target = float(goal["target_value"])
                db_status = str(goal["status"])
                snap = snapshot.get(str(goal_id)) or {}
                snap_target = float(snap["target_value"]) if snap.get("target_value") is not None else db_target
                snap_status = str(snap["status"]) if snap.get("status") is not None else db_status

                updates: dict[str, Any] = {}
                conflict_fields: list[str] = []

                if sheet_target is not None and abs(sheet_target - db_target) > 1e-6:
                    if snap and abs(db_target - snap_target) > 1e-6 and abs(sheet_target - snap_target) > 1e-6:
                        conflict_fields.append("target_value")
                    else:
                        updates["target_value"] = sheet_target

                if sheet_status is not None and sheet_status != db_status:
                    if snap and db_status != snap_status and sheet_status != snap_status:
                        conflict_fields.append("status")
                    else:
                        updates["status"] = sheet_status

                if conflict_fields:
                    conflict_entry = {
                        "goal_id": goal_id,
                        "fields": conflict_fields,
                        "resolution": "db_wins",
                        "db_values": {"target_value": db_target, "status": db_status},
                        "sheet_values": {"target_value": sheet_target, "status": sheet_status},
                        "snapshot_values": {"target_value": snap_target, "status": snap_status},
                    }
                    conflicts.append(conflict_entry)
                    await uow.audit.record(
                        correlation_id=correlation_id,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        action="workspace_sync.goals_conflict",
                        entity_type="growth_goal",
                        entity_id=goal_id,
                        before=conflict_entry["db_values"],
                        after=conflict_entry,
                    )

                if updates:
                    before_vals = {"target_value": db_target, "status": db_status}
                    updated_goal = await uow.goals.update_fields(goal_id, **updates)
                    if updated_goal is not None:
                        reconciled.append({"goal_id": goal_id, "updates": updates})
                        await uow.audit.record(
                            correlation_id=correlation_id,
                            actor_id=actor_id,
                            actor_scope=actor_scope,
                            action="workspace_sync.goal_reconciled_from_sheet",
                            entity_type="growth_goal",
                            entity_id=goal_id,
                            before=before_vals,
                            after=updates,
                        )
                        await uow.outbox.emit(
                            "ws.broadcast", {"type": "goal.updated", "payload": updated_goal}
                        )

        return {
            "skipped": False,
            "spreadsheet_id": sheet_id,
            "tab": goals_tab,
            "reconciled": reconciled,
            "conflicts": conflicts,
            "skipped_finalized": skipped_finalized,
        }

    async def sync_ops(
        self,
        *,
        calendar: bool = True,
        sheets: bool = True,
        force: bool = False,
        reconcile_goals: bool = False,
        property_key: str | None = None,
        account_id: int | None = None,
        account_label: str | None = None,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "workspace-sync",
    ) -> dict[str, Any]:
        SyncGuard.assert_force_allowed(force, actor_scope)
        cal_result: dict[str, Any] = {"skipped": True, "reason": "calendar=False"}
        sheet_result: dict[str, Any] = {"skipped": True, "reason": "sheets=False"}
        reconcile_result: dict[str, Any] | None = None
        cooldown = self._settings.sync_cooldown_workspace_ops_hours * 3600

        async with self._uow_factory() as uow:
            cal_binding = await uow.sync_bindings.get_by_type(
                WorkspaceBindingType.CALENDAR_GOALS.value, property_key=property_key
            )
            sheet_binding = await uow.sync_bindings.get_by_type(
                WorkspaceBindingType.SHEET_MASTER.value, property_key=property_key
            )

        sheet_cfg: dict[str, Any] = {}
        if sheet_binding and sheet_binding.get("config_json"):
            try:
                parsed = json.loads(str(sheet_binding["config_json"]))
                if isinstance(parsed, dict):
                    sheet_cfg = parsed
            except ValueError:
                sheet_cfg = {}

        should_reconcile = reconcile_goals or bool(sheet_cfg.get("reconcile_goals_board"))
        if sheets and should_reconcile:
            reconcile_result = await self.reconcile_goals_from_sheet(
                property_key=property_key,
                account_id=account_id,
                account_label=account_label,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )

        if calendar:
            cal_id = (
                str(cal_binding["external_id"])
                if cal_binding
                else self._settings.google_calendar_id
            )
            if not cal_id:
                cal_result = {
                    "skipped": True,
                    "reason": "No Google Calendar bound (set OAS_GOOGLE_CALENDAR_ID or bind calendar_goals)",
                }
            else:
                cal_acct_id = await self._workspaces.resolve_ops_account_id(
                    preferred_account_id=(
                        account_id
                        if account_id is not None
                        else (int(cal_binding["workspace_account_id"]) if cal_binding else None)
                    ),
                    preferred_account_label=account_label,
                    required_scopes={CALENDAR_EVENTS_SCOPE},
                )
                async with self._uow_factory() as uow:
                    goals = await uow.goals.list_for_workspace_sync(limit=100)
                cal_hash_input = {
                    "calendar_id": cal_id,
                    "goals": [
                        {
                            "id": g["id"],
                            "title": g["title"],
                            "description": g.get("description"),
                            "cadence": g["cadence"],
                            "goal_type": g["goal_type"],
                            "metric_key": g.get("metric_key"),
                            "target_value": g["target_value"],
                            "current_value": g["current_value"],
                            "unit": g["unit"],
                            "status": g["status"],
                            "period_start": g["period_start"],
                            "period_end": g["period_end"],
                        }
                        for g in goals
                    ],
                }
                cal_hash = SyncGuard.compute_payload_hash(cal_hash_input)

                async def _run_calendar(_state: dict[str, Any] | None) -> SyncOutcome:
                    try:
                        synced_events = 0
                        for g in goals:
                            ev_id = await self._ops_sync.upsert_goal_calendar_event(
                                account_id=cal_acct_id,
                                calendar_id=cal_id,
                                goal=g,
                            )
                            if g.get("calendar_event_id") != ev_id:
                                async with self._uow_factory() as uow:
                                    await uow.goals.update_fields(
                                        int(g["id"]), calendar_event_id=ev_id
                                    )
                            synced_events += 1
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.CALENDAR_GOALS.value,
                                property_key=str(cal_binding["property_key"]) if cal_binding else None,
                                error=None,
                            )
                        return SyncOutcome(
                            payload={
                                "skipped": False,
                                "calendar_id": cal_id,
                                "events_upserted": synced_events,
                            }
                        )
                    except Exception as exc:
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.CALENDAR_GOALS.value,
                                property_key=str(cal_binding["property_key"]) if cal_binding else None,
                                error=str(exc),
                            )
                        raise

                if self._sync_guard is None:
                    cal_result = (await _run_calendar(None)).payload
                else:
                    cal_result = await self._sync_guard.execute(
                        "workspace_ops:calendar",
                        cooldown_seconds=cooldown,
                        force=force,
                        actor_scope=actor_scope,
                        payload_hash=cal_hash,
                        require_dirty_hash=True,
                        runner=_run_calendar,
                    )

        if sheets:
            sheet_id = (
                str(sheet_binding["external_id"])
                if sheet_binding
                else self._settings.google_sheet_id
            )
            if not sheet_id:
                sheet_result = {
                    "skipped": True,
                    "reason": "No Master Google Sheet bound (set OAS_GOOGLE_SHEET_ID or bind sheet_master)",
                }
            else:
                sheet_acct_id = await self._workspaces.resolve_ops_account_id(
                    preferred_account_id=(
                        account_id
                        if account_id is not None
                        else (
                            int(sheet_binding["workspace_account_id"])
                            if sheet_binding
                            else None
                        )
                    ),
                    preferred_account_label=account_label,
                    required_scopes={SHEETS_SCOPE},
                )
                tabs_data = await self._build_sheet_tabs_payload(sheet_binding)
                sheet_hash = SyncGuard.compute_payload_hash(
                    {"spreadsheet_id": sheet_id, "tabs_data": tabs_data}
                )

                async def _run_sheets(_state: dict[str, Any] | None) -> SyncOutcome:
                    try:
                        sheet_out = await self._ops_sync.sync_master_sheet(
                            account_id=sheet_acct_id,
                            spreadsheet_id=sheet_id,
                            tabs_data=tabs_data,
                        )
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.SHEET_MASTER.value,
                                property_key=str(sheet_binding["property_key"]) if sheet_binding else None,
                                error=None,
                            )
                            if sheet_binding is not None:
                                goals_for_snap, _ = await uow.goals.list_filtered(limit=200)
                                snap = {
                                    str(g["id"]): {
                                        "target_value": float(g["target_value"]),
                                        "status": str(g["status"]),
                                    }
                                    for g in goals_for_snap
                                }
                                updated_cfg = {**sheet_cfg, "goals_board_snapshot": snap}
                                await uow.sync_bindings.update_config_json(
                                    int(sheet_binding["id"]), updated_cfg
                                )
                        return SyncOutcome(payload={"skipped": False, **sheet_out})
                    except Exception as exc:
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.SHEET_MASTER.value,
                                property_key=str(sheet_binding["property_key"]) if sheet_binding else None,
                                error=str(exc),
                            )
                        raise

                if self._sync_guard is None:
                    sheet_result = (await _run_sheets(None)).payload
                else:
                    sheet_result = await self._sync_guard.execute(
                        "workspace_ops:sheet",
                        cooldown_seconds=cooldown,
                        force=force,
                        actor_scope=actor_scope,
                        payload_hash=sheet_hash,
                        require_dirty_hash=True,
                        runner=_run_sheets,
                    )

        did_sync = (not cal_result.get("skipped")) or (not sheet_result.get("skipped"))
        if did_sync:
            async with self._uow_factory() as uow:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="workspace_sync.completed",
                    entity_type="workspace_sync",
                    entity_id="ops",
                    after={"calendar": cal_result, "sheets": sheet_result},
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {
                        "type": "workspace_sync.completed",
                        "payload": {"calendar": cal_result, "sheets": sheet_result},
                    },
                )

        statuses = [
            str(r.get("status"))
            for r in (cal_result, sheet_result)
            if r.get("status")
        ]
        if did_sync:
            overall_status = "ok"
        elif "skipped_backoff" in statuses:
            overall_status = "skipped_backoff"
        elif "skipped_fresh" in statuses:
            overall_status = "skipped_fresh"
        else:
            overall_status = "ok"

        return {
            "status": overall_status,
            "cached": not did_sync and overall_status != "ok",
            "calendar": cal_result,
            "sheets": sheet_result,
            "reconcile": reconcile_result,
        }

    async def _build_sheet_tabs_payload(
        self, sheet_binding: dict[str, Any] | None
    ) -> dict[str, list[list[Any]]]:
        cfg: dict[str, Any] = {}
        if sheet_binding and sheet_binding.get("config_json"):
            try:
                cfg = json.loads(str(sheet_binding["config_json"]))
            except ValueError:
                cfg = {}
        raw_tabs = cfg.get("tabs")
        tab_names: dict[str, Any] = raw_tabs if isinstance(raw_tabs, dict) else {}
        kpi_tab = str(tab_names.get("daily_kpis") or "Daily_KPIs")
        goals_tab = str(tab_names.get("goals_board") or "Goals_Board")
        bugs_tab = str(tab_names.get("bug_reports") or "Bug_Reports")
        prs_tab = str(tab_names.get("codebase_prs") or "Codebase_PRs")

        async with self._uow_factory() as uow:
            daily_series = await uow.analytics.list_daily_series(days=30)
            goals, _ = await uow.goals.list_filtered(limit=200)
            bugs, _ = await uow.bugs.list_filtered(limit=200)
            prs, _ = await uow.prs.list_filtered(limit=200)

            kpi_rows: list[list[Any]] = [
                [
                    "Date",
                    "GSC Clicks",
                    "GSC Impressions",
                    "GSC CTR",
                    "Avg Position",
                    "GA4 Sessions",
                    "Engaged Sessions",
                    "Active Users",
                    "Indexed Pages",
                    "Outreach Sent",
                    "Replies",
                ]
            ]
            for row in daily_series:
                d_iso = str(row["date"])
                d_obj = datetime.strptime(d_iso, "%Y-%m-%d").date()
                day_start = datetime.combine(d_obj, time.min)
                day_end = day_start + timedelta(days=1)
                sent_cnt = await uow.outreach.count_sent_since(since=day_start) - await uow.outreach.count_sent_since(since=day_end)
                rep_cnt = await uow.replies.count_since(day_start) - await uow.replies.count_since(day_end)
                kpi_rows.append(
                    [
                        d_iso,
                        row["clicks"],
                        row["impressions"],
                        row["ctr"],
                        row["avg_position"] if row["avg_position"] is not None else "",
                        row["sessions"],
                        row["engaged_sessions"],
                        row["active_users"],
                        row["indexed_pages"] if row["indexed_pages"] is not None else "",
                        max(0, sent_cnt),
                        max(0, rep_cnt),
                    ]
                )

        goals_rows: list[list[Any]] = [
            [
                "ID",
                "Cadence",
                "Type",
                "Title",
                "Target",
                "Current",
                "% Complete",
                "Status",
                "Period",
                "Linked Entity",
            ]
        ]
        for g in goals:
            target = float(g["target_value"] or 1.0)
            curr = float(g["current_value"] or 0.0)
            pct = round(min(100.0, (curr / target) * 100.0), 1) if target > 0 else 0.0
            linked = (
                f"{g['linked_entity_type']}#{g['linked_entity_id']}"
                if g.get("linked_entity_type") and g.get("linked_entity_id")
                else ""
            )
            goals_rows.append(
                [
                    g["id"],
                    g["cadence"],
                    g["goal_type"],
                    g["title"],
                    target,
                    curr,
                    pct,
                    g["status"],
                    f"{g['period_start']}..{g['period_end']}",
                    linked,
                ]
            )

        bugs_rows: list[list[Any]] = [
            [
                "ID",
                "Severity",
                "Status",
                "Source",
                "Title",
                "Affected URL",
                "GitHub Issue",
                "Linked PR",
            ]
        ]
        for b in bugs:
            bugs_rows.append(
                [
                    b["id"],
                    b["severity"],
                    b["status"],
                    b["source"],
                    b["title"],
                    b.get("affected_url") or "",
                    b.get("github_issue_url") or (f"#{b['github_issue_number']}" if b.get("github_issue_number") else ""),
                    b.get("linked_pr_url") or (f"#{b['linked_pr_number']}" if b.get("linked_pr_number") else ""),
                ]
            )

        prs_rows: list[list[Any]] = [
            [
                "PR #",
                "Title",
                "Branch",
                "Status",
                "Pages Changed",
                "Linked Goal ID",
                "Merged Date",
                "URL",
            ]
        ]
        for p in prs:
            prs_rows.append(
                [
                    p["pr_number"],
                    p["title"],
                    p["branch_name"],
                    p["status"],
                    p["changed_pages_count"],
                    p.get("linked_goal_id") or "",
                    str(p["merged_at"]) if p.get("merged_at") else "",
                    p["github_url"],
                ]
            )

        return {
            kpi_tab: kpi_rows,
            goals_tab: goals_rows,
            bugs_tab: bugs_rows,
            prs_tab: prs_rows,
        }
