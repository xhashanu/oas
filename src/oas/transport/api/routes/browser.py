"""Owner-only REST routes for the shared persistent browser, Vault capture, and proxy relay."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.domain.errors import PolicyDeniedError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/browser", tags=["browser"])


async def require_owner_browser_principal(
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> Principal:
    """Block agent/MCP keys even if misconfigured; allow owner dashboard/master principals only."""
    if "agent:mcp" in principal.scopes and "admin:*" not in principal.scopes:
        raise PolicyDeniedError(
            "OWNER_BROWSER_FORBIDDEN",
            "Agent keys cannot control the owner Live Browser or proxy settings",
            status_code=403,
        )
    return principal


class TakeControlRequest(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    action_id: int | None = None
    tab_id: str | None = Field(default=None, max_length=128)


class ReleaseControlRequest(BaseModel):
    save_domain_session: bool = True
    handoff_action_id: int | None = None


class LoadHumanQueueRequest(BaseModel):
    statuses: list[str] = Field(default_factory=lambda: ["needs_human_action"])
    action_ids: list[int] | None = None
    limit: int = Field(default=20, ge=1, le=25)


class CompleteTabHandoffRequest(BaseModel):
    action_id: int | None = None
    save_domain_session: bool = True
    enqueue_execution: bool = True
    auto_advance: bool = True
    release_if_queue_empty: bool = False


class NavigateBrowserRequest(BaseModel):
    action: Literal["goto", "back", "forward", "reload", "new_tab", "activate_tab", "close_tab"] = (
        "goto"
    )
    url: str | None = Field(default=None, max_length=2048)
    tab_id: str | None = Field(default=None, max_length=128)


class SaveLoginToVaultRequest(BaseModel):
    platform_name: str | None = Field(default=None, max_length=120)
    login_email: str | None = Field(default=None, max_length=255)
    profile_url: str | None = Field(default=None, max_length=2048)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)
    domain: str | None = Field(default=None, max_length=255)


class UpdateBrowserProxyRequest(BaseModel):
    enabled: bool = False
    fail_closed: bool = True
    label: str | None = Field(default=None, max_length=80)
    protocol: Literal["http", "https", "socks5", "socks5h"] = "http"
    host: str = Field(default="", max_length=255)
    port: int = Field(default=8080, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)
    clear_credentials: bool = False
    bypass_hosts: list[str] = Field(default_factory=list)


class TestBrowserProxyRequest(BaseModel):
    enabled: bool | None = None
    fail_closed: bool | None = None
    label: str | None = Field(default=None, max_length=80)
    protocol: Literal["http", "https", "socks5", "socks5h"] | None = None
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)
    clear_credentials: bool = False


@router.get("/status")
async def get_browser_status(
    request: Request,
    _principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.get_status()


@router.get("/context")
async def get_browser_context(
    request: Request,
    url: str | None = Query(default=None),
    tab_id: str | None = Query(default=None),
    _principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.get_domain_context(url, tab_id=tab_id)


@router.post("/take-control")
async def take_browser_control(
    request: Request,
    body: TakeControlRequest | None = None,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.acquire_human_control(
        principal.sub,
        target_url=body.url if body else None,
        action_id=body.action_id if body else None,
        tab_id=body.tab_id if body else None,
        correlation_id=corr_id,
    )


@router.post("/release")
async def release_browser_control(
    request: Request,
    body: ReleaseControlRequest | None = None,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.release_human_control(
        principal.sub,
        save_domain_session=body.save_domain_session if body else True,
        handoff_action_id=body.handoff_action_id if body else None,
        correlation_id=corr_id,
    )


@router.post("/load-human-queue")
async def load_human_browser_queue(
    request: Request,
    body: LoadHumanQueueRequest | None = None,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or LoadHumanQueueRequest()
    return await get_container(request).shared_browser.load_human_queue(
        principal.sub,
        statuses=payload.statuses,
        action_ids=payload.action_ids,
        limit=payload.limit,
        correlation_id=corr_id,
    )


@router.post("/tabs/{tab_id}/complete-handoff")
async def complete_browser_tab_handoff(
    tab_id: str,
    request: Request,
    body: CompleteTabHandoffRequest | None = None,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or CompleteTabHandoffRequest()
    return await get_container(request).shared_browser.complete_tab_handoff(
        principal.sub,
        tab_id=tab_id,
        action_id=payload.action_id,
        save_domain_session=payload.save_domain_session,
        enqueue_execution=payload.enqueue_execution,
        auto_advance=payload.auto_advance,
        release_if_queue_empty=payload.release_if_queue_empty,
        correlation_id=corr_id,
    )


@router.post("/navigate")
async def navigate_shared_browser(
    body: NavigateBrowserRequest,
    request: Request,
    principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.navigate(
        principal.sub,
        action=body.action,
        url=body.url,
        tab_id=body.tab_id,
    )


@router.post("/tabs/prune")
async def prune_shared_browser_tabs(
    request: Request,
    principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    svc = get_container(request).shared_browser
    reconciled = await svc.reconcile_tabs(actor_id=principal.sub)
    return {"reconciled": reconciled, "status": await svc.get_status()}


@router.post("/save-to-vault")
async def save_browser_login_to_vault(
    body: SaveLoginToVaultRequest,
    request: Request,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.capture_current_login_to_vault(
        principal.sub,
        platform_name=body.platform_name,
        login_email=body.login_email,
        profile_url=body.profile_url,
        username=body.username,
        password=body.password,
        domain=body.domain,
        correlation_id=corr_id,
    )


@router.get("/proxy")
async def get_browser_proxy(
    request: Request,
    _principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.get_proxy_config()


@router.put("/proxy")
async def update_browser_proxy(
    body: UpdateBrowserProxyRequest,
    request: Request,
    principal: Principal = Depends(require_owner_browser_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).shared_browser.update_proxy_config(
        enabled=body.enabled,
        fail_closed=body.fail_closed,
        label=body.label,
        protocol=body.protocol,
        host=body.host,
        port=body.port,
        username=body.username,
        password=body.password,
        clear_credentials=body.clear_credentials,
        bypass_hosts=body.bypass_hosts,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/proxy/test")
async def test_browser_proxy(
    request: Request,
    body: TestBrowserProxyRequest | None = None,
    principal: Principal = Depends(require_owner_browser_principal),
) -> dict[str, Any]:
    cand = body.model_dump(exclude_none=True) if body is not None else None
    if cand == {}:
        cand = None
    return await get_container(request).shared_browser.test_proxy_config(
        candidate=cand,
        actor_id=principal.sub,
    )
