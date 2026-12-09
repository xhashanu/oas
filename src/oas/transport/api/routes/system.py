"""System sync-state & cache status endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, require_scope

router = APIRouter(prefix="/system", tags=["system"])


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
