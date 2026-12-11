"""System sync-state & cache status endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.domain.errors import PolicyDeniedError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/system", tags=["system"])


class PullMainRequest(BaseModel):
    run_migrations: bool = False


def _require_owner_dashboard_write(principal: Principal) -> None:
    if "agent:mcp" in principal.scopes and "admin:*" not in principal.scopes:
        raise PolicyDeniedError(
            "OWNER_SYSTEM_UPDATE_FORBIDDEN",
            "System git fetch/pull is restricted to the dashboard owner.",
            status_code=403,
        )


@router.get("/sync-status")
async def get_system_sync_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Return server-side sync_state rows, total calls saved, and configured cooldowns."""
    c = get_container(request)
    async with c.uow_factory() as uow:
        states = await uow.sync_state.list_states()
    total_saved = sum(int(s.get("calls_saved_count") or 0) for s in states)
    return {
        "states": states,
        "total_calls_saved": total_saved,
        "cooldown_hours": {
            "analytics": c.settings.sync_cooldown_analytics_hours,
            "snapshot": c.settings.sync_cooldown_snapshot_hours,
            "github": c.settings.sync_cooldown_github_hours,
            "workspace_ops": c.settings.sync_cooldown_workspace_ops_hours,
            "search_cache": c.settings.search_cache_ttl_hours,
        },
        "site_profile": {
            "site_name": c.settings.site_name,
            "site_domain": c.settings.site_domain,
            "site_base_url": c.settings.site_base_url,
            "repo_path": str(c.settings.repo_path) if c.settings.repo_path else None,
            "site_public_dir": c.settings.site_public_dir,
            "site_migrations_dir": c.settings.site_migrations_dir,
            "github_repo": c.settings.github_repo,
            "brand_mention_exclude_domains": list(c.settings.brand_mention_exclude_domains),
            "politeness_default_delay_seconds": 2.0,
        },
    }


@router.get("/verifier-status")
async def get_verifier_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Return configured email verifiers, daily API credit quota, prospect counts, and lychee status."""
    c = get_container(request)
    status = await c.email_verification.get_verifier_status()
    status["lychee"] = {
        "available": c.lychee.is_available(),
        "binary": c.settings.lychee_bin,
        "cache_dir": str(c.settings.lychee_cache_dir),
    }
    return status


@router.get("/updates")
async def get_system_updates(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Return active version, release history, git state, and update timeline (read-only)."""
    c = get_container(request)
    return await c.system_updates.get_update_status(fetch_remote=False, limit=limit)


@router.post("/updates/check")
async def check_system_updates(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    """Fetch origin/main tags and return refreshed update status (owner only)."""
    _require_owner_dashboard_write(principal)
    c = get_container(request)
    return await c.system_updates.get_update_status(fetch_remote=True, limit=limit)


@router.post("/pull-main")
async def pull_main_branch(
    request: Request,
    body: PullMainRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    """Safely fast-forward pull origin/main into the local checkout (owner only)."""
    _require_owner_dashboard_write(principal)
    c = get_container(request)
    return await c.system_updates.pull_main_branch(
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
        run_migrations=bool(body.run_migrations) if body else False,
    )
