"""Integration tests for /api/v1/system/updates, /check, and /pull-main RBAC and contracts."""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.transport.api.app import create_app


async def test_system_updates_api_rbac_and_contracts(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    container.system_updates.get_update_status = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "app_version": "2.0.0",
            "alembic_revision": "0016_test",
            "git_available": True,
            "branch": "main",
            "detached": False,
            "head_sha": "1111111111111111111111111111111111111111",
            "head_short_sha": "1111111",
            "head_message": "feat: test",
            "head_timestamp": "2026-12-11T12:00:00Z",
            "dirty": False,
            "dirty_files": [],
            "origin_main_sha": "1111111111111111111111111111111111111111",
            "ahead_count": 0,
            "behind_count": 0,
            "current_release": None,
            "release_matches_head": False,
            "release_history": [],
            "pending_commits": [],
            "recent_commits": [],
            "timeline": [],
        }
    )
    container.system_updates.pull_main_branch = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "already_up_to_date": True,
            "previous_sha": "1111111111111111111111111111111111111111",
            "new_sha": "1111111111111111111111111111111111111111",
            "commits_pulled": 0,
            "changed_files_count": 0,
            "migrations_changed": False,
            "deps_changed": False,
            "frontend_changed": False,
            "restart_recommended": False,
            "migrations_ran": False,
            "migrations_output": None,
            "vps_finish_command": None,
            "status": await container.system_updates.get_update_status(),
        }
    )

    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert login_resp.status_code == 200
        dash_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

        # Owner can read updates
        get_resp = await client.get("/api/v1/system/updates", headers=dash_headers)
        assert get_resp.status_code == 200
        assert get_resp.json()["app_version"] == "2.0.0"

        # Agent key is blocked from remote fetch & pull-main with 403
        agent_check = await client.post("/api/v1/system/updates/check", headers=agent_headers)
        assert agent_check.status_code == 403

        agent_pull = await client.post("/api/v1/system/pull-main", headers=agent_headers)
        assert agent_pull.status_code == 403

        # Owner can check and pull
        owner_check = await client.post("/api/v1/system/updates/check", headers=dash_headers)
        assert owner_check.status_code == 200

        owner_pull = await client.post(
            "/api/v1/system/pull-main",
            headers=dash_headers,
            json={"run_migrations": False},
        )
        assert owner_pull.status_code == 200
        assert owner_pull.json()["already_up_to_date"] is True
