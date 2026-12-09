"""Google Calendar goal event upsert/delete and 4-tab Google Sheets master sync."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

from oas.domain.enums import (
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_READONLY_SCOPE,
    CALENDAR_SCOPE,
    DRIVE_READONLY_SCOPE,
    SHEETS_READONLY_SCOPE,
    SHEETS_SCOPE,
)
from oas.infra.gmail_client import (
    CALENDAR_API_BASE,
    DRIVE_API_BASE,
    SHEETS_API_BASE,
    WorkspaceApiClient,
)


def _to_date(val: date | str) -> date:
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val))


def _format_goal_summary(goal: dict[str, Any]) -> str:
    target = float(goal.get("target_value") or 1.0)
    current = float(goal.get("current_value") or 0.0)
    pct = min(100, int(round((current / target) * 100))) if target > 0 else 0
    status = str(goal.get("status") or "active")
    title = str(goal.get("title") or "Goal")
    if status == "achieved":
        prefix = f"[✓ {pct}%]"
    elif status == "missed":
        prefix = f"[MISSED {pct}%]"
    elif status == "paused":
        prefix = f"[PAUSED {pct}%]"
    else:
        prefix = f"[{pct}%]"
    return f"{prefix} {title}"


class WorkspaceOpsSyncClient:
    """Mirrors Growth OS goals into Google Calendar and KPI/Ops ledgers into Google Sheets."""

    def __init__(self, workspace_api: WorkspaceApiClient) -> None:
        self._api = workspace_api

    async def list_calendars(self, *, account_id: int) -> list[dict[str, Any]]:
        """List Google Calendars if calendar.readonly is granted, else fallback to primary hint."""
        try:
            resp = await self._api.request_google_api(
                account_id,
                "GET",
                f"{CALENDAR_API_BASE}/users/me/calendarList",
                accepted_scopes={CALENDAR_READONLY_SCOPE, CALENDAR_SCOPE},
                params={"maxResults": 100},
            )
            resp.raise_for_status()
            return [
                {
                    "id": str(item.get("id") or ""),
                    "summary": str(item.get("summary") or item.get("id") or ""),
                    "primary": bool(item.get("primary")),
                }
                for item in resp.json().get("items", [])
                if item.get("id")
            ]
        except Exception:
            return [
                {
                    "id": "primary",
                    "summary": "Primary Calendar (or paste a secondary Calendar ID)",
                    "primary": True,
                }
            ]

    async def list_spreadsheets(self, *, account_id: int) -> list[dict[str, str]]:
        """List accessible Google Spreadsheets using drive.readonly scope."""
        resp = await self._api.request_google_api(
            account_id,
            "GET",
            f"{DRIVE_API_BASE}/files",
            required_scope=DRIVE_READONLY_SCOPE,
            params={
                "q": "mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false",
                "pageSize": 50,
                "orderBy": "modifiedTime desc",
                "fields": "files(id,name,modifiedTime)",
            },
        )
        resp.raise_for_status()
        return [
            {
                "id": str(f.get("id") or ""),
                "name": str(f.get("name") or f.get("id") or ""),
                "modified_time": str(f.get("modifiedTime") or ""),
            }
            for f in resp.json().get("files", [])
            if f.get("id")
        ]

    async def create_calendar(
        self,
        *,
        account_id: int,
        summary: str,
        time_zone: str = "UTC",
    ) -> dict[str, Any]:
        """Create a new secondary Google Calendar using full calendar scope."""
        clean_summary = summary.strip() or "OAS Growth OS Goals"
        clean_tz = time_zone.strip() or "UTC"
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            f"{CALENDAR_API_BASE}/calendars",
            required_scope=CALENDAR_SCOPE,
            json_body={"summary": clean_summary, "timeZone": clean_tz},
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "id": str(data.get("id") or ""),
            "summary": str(data.get("summary") or clean_summary),
            "time_zone": str(data.get("timeZone") or clean_tz),
        }

    async def create_spreadsheet(
        self,
        *,
        account_id: int,
        title: str,
        tab_titles: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a new Master Google Sheet with pre-provisioned Growth OS tabs."""
        clean_title = title.strip() or "OAS Growth OS Master"
        tabs = tab_titles or ["Daily_KPIs", "Goals_Board", "Bug_Reports", "Codebase_PRs"]
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            f"{SHEETS_API_BASE}/spreadsheets",
            required_scope=SHEETS_SCOPE,
            json_body={
                "properties": {"title": clean_title},
                "sheets": [{"properties": {"title": tab}} for tab in tabs],
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "id": str(data.get("spreadsheetId") or ""),
            "name": str(data.get("properties", {}).get("title") or clean_title),
            "url": str(data.get("spreadsheetUrl") or ""),
            "tabs": tabs,
        }

    async def upsert_goal_calendar_event(
        self,
        *,
        account_id: int,
        calendar_id: str,
        goal: dict[str, Any],
    ) -> str:
        """Idempotently upsert a goal all-day event keyed by extendedProperties.private.oas_goal_id."""
        cal_enc = quote(calendar_id.strip(), safe="")
        goal_id_str = str(goal["id"])
        p_start = _to_date(goal["period_start"])
        p_end = _to_date(goal["period_end"])
        # Google Calendar all-day end.date is exclusive
        end_exclusive = max(p_start, p_end) + timedelta(days=1)

        status = str(goal.get("status") or "active")
        color_id = "10" if status == "achieved" else ("11" if status == "missed" else "9")
        desc_parts = [
            f"Cadence: {goal.get('cadence')} | Type: {goal.get('goal_type')} | Status: {status}",
            f"Progress: {goal.get('current_value')} / {goal.get('target_value')} {goal.get('unit', 'count')}",
        ]
        if goal.get("metric_key"):
            desc_parts.append(f"Metric Key: {goal['metric_key']}")
        if goal.get("description"):
            desc_parts.append(f"\n{goal['description']}")

        event_body: dict[str, Any] = {
            "summary": _format_goal_summary(goal),
            "description": "\n".join(desc_parts),
            "start": {"date": p_start.isoformat()},
            "end": {"date": end_exclusive.isoformat()},
            "colorId": color_id,
            "extendedProperties": {"private": {"oas_goal_id": goal_id_str}},
        }

        event_id: str | None = (
            str(goal["calendar_event_id"]).strip() if goal.get("calendar_event_id") else None
        )
        if event_id:
            patch_url = f"{CALENDAR_API_BASE}/calendars/{cal_enc}/events/{quote(event_id, safe='')}"
            resp = await self._api.request_google_api(
                account_id,
                "PATCH",
                patch_url,
                accepted_scopes={CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
                json_body=event_body,
            )
            if resp.status_code not in {404, 410}:
                resp.raise_for_status()
                return str(resp.json()["id"])
            event_id = None

        # Lookup by privateExtendedProperty before inserting to prevent duplicates
        search_url = f"{CALENDAR_API_BASE}/calendars/{cal_enc}/events"
        list_resp = await self._api.request_google_api(
            account_id,
            "GET",
            search_url,
            accepted_scopes={CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
            params={
                "privateExtendedProperty": f"oas_goal_id={goal_id_str}",
                "maxResults": 5,
            },
        )
        list_resp.raise_for_status()
        items = list_resp.json().get("items", [])
        if items:
            found_id = str(items[0]["id"])
            patch_url = f"{CALENDAR_API_BASE}/calendars/{cal_enc}/events/{quote(found_id, safe='')}"
            patch_resp = await self._api.request_google_api(
                account_id,
                "PATCH",
                patch_url,
                accepted_scopes={CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
                json_body=event_body,
            )
            patch_resp.raise_for_status()
            return str(patch_resp.json()["id"])

        create_resp = await self._api.request_google_api(
            account_id,
            "POST",
            search_url,
            accepted_scopes={CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
            json_body=event_body,
        )
        create_resp.raise_for_status()
        return str(create_resp.json()["id"])

    async def delete_goal_calendar_event(
        self,
        *,
        account_id: int,
        calendar_id: str,
        event_id: str,
    ) -> bool:
        """Delete a Google Calendar event associated with a removed goal (ignores 404/410)."""
        cal_enc = quote(calendar_id.strip(), safe="")
        ev_enc = quote(event_id.strip(), safe="")
        resp = await self._api.request_google_api(
            account_id,
            "DELETE",
            f"{CALENDAR_API_BASE}/calendars/{cal_enc}/events/{ev_enc}",
            accepted_scopes={CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
        )
        if resp.status_code in {404, 410}:
            return False
        resp.raise_for_status()
        return True

    async def sync_master_sheet(
        self,
        *,
        account_id: int,
        spreadsheet_id: str,
        tabs_data: dict[str, list[list[Any]]],
    ) -> dict[str, Any]:
        """
        One-way mirror of Growth OS tables into Master Google Sheet tabs.

        Auto-creates missing tabs, batch-clears existing values, and writes with
        valueInputOption='RAW' so external queries/titles never trigger formula injection.
        """
        sid = quote(spreadsheet_id.strip(), safe="")
        meta_resp = await self._api.request_google_api(
            account_id,
            "GET",
            f"{SHEETS_API_BASE}/spreadsheets/{sid}",
            required_scope=SHEETS_SCOPE,
            params={"fields": "sheets.properties.title"},
        )
        meta_resp.raise_for_status()
        existing_titles = {
            str(s.get("properties", {}).get("title") or "")
            for s in meta_resp.json().get("sheets", [])
        }

        missing = [tab for tab in tabs_data if tab not in existing_titles]
        if missing:
            add_resp = await self._api.request_google_api(
                account_id,
                "POST",
                f"{SHEETS_API_BASE}/spreadsheets/{sid}:batchUpdate",
                required_scope=SHEETS_SCOPE,
                json_body={
                    "requests": [
                        {"addSheet": {"properties": {"title": tab}}} for tab in missing
                    ]
                },
            )
            add_resp.raise_for_status()

        clear_resp = await self._api.request_google_api(
            account_id,
            "POST",
            f"{SHEETS_API_BASE}/spreadsheets/{sid}/values:batchClear",
            required_scope=SHEETS_SCOPE,
            json_body={"ranges": [f"{tab}!A:Z" for tab in tabs_data]},
        )
        clear_resp.raise_for_status()

        data_entries = [
            {
                "range": f"{tab}!A1",
                "majorDimension": "ROWS",
                "values": rows,
            }
            for tab, rows in tabs_data.items()
        ]
        write_resp = await self._api.request_google_api(
            account_id,
            "POST",
            f"{SHEETS_API_BASE}/spreadsheets/{sid}/values:batchUpdate",
            required_scope=SHEETS_SCOPE,
            json_body={
                "valueInputOption": "RAW",
                "data": data_entries,
            },
        )
        write_resp.raise_for_status()
        return {
            "spreadsheet_id": spreadsheet_id,
            "tabs_created": missing,
            "tabs_updated": list(tabs_data.keys()),
            "rows_written": {tab: len(rows) for tab, rows in tabs_data.items()},
        }

    async def read_sheet_tab(
        self,
        *,
        account_id: int,
        spreadsheet_id: str,
        tab_name: str,
        range_suffix: str = "A1:J500",
    ) -> list[list[Any]]:
        """Read rows from a specific Google Sheet tab for bidirectional reconciliation."""
        sid = quote(spreadsheet_id.strip(), safe="")
        range_a1 = quote(f"{tab_name}!{range_suffix}", safe="!:")
        resp = await self._api.request_google_api(
            account_id,
            "GET",
            f"{SHEETS_API_BASE}/spreadsheets/{sid}/values/{range_a1}",
            accepted_scopes={SHEETS_READONLY_SCOPE, SHEETS_SCOPE},
        )
        if resp.status_code == 400:
            return []
        resp.raise_for_status()
        values = resp.json().get("values")
        return list(values) if isinstance(values, list) else []
