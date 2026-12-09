"""Google Workspace credential vault, PKCE OAuth callbacks, and account management."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from oas.domain.enums import AccountRole, AccountStatus, WarmupPhase, WorkspaceBindingType
from oas.domain.errors import WorkspaceAuthError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class SendManualEmailRequest(BaseModel):
    to_email: str
    subject: str
    body_text: str
    gmail_thread_id: str | None = None
    in_reply_to: str | None = None
    references: str | None = None
    include_unsubscribe: bool = False
    override_warmup: bool = False
    idempotency_key: str | None = None


class MarkThreadReadRequest(BaseModel):
    unread: bool = False


class CreateOAuthWorkspaceRequest(BaseModel):
    label: str
    email_address: str
    from_name: str
    account_role: AccountRole = AccountRole.OUTREACH
    is_trial_account: bool = False


class CreateDwdWorkspaceRequest(BaseModel):
    label: str
    email_address: str
    from_name: str
    service_account_json: dict[str, Any]
    account_role: AccountRole = AccountRole.OUTREACH
    is_trial_account: bool = False


class UpdateWorkspaceRequest(BaseModel):
    warmup_phase: WarmupPhase | None = None
    daily_cap: int | None = None
    status: AccountStatus | None = None
    account_role: AccountRole | None = None


class UpsertSyncBindingRequest(BaseModel):
    binding_type: WorkspaceBindingType
    workspace_account_id: int
    external_id: str
    property_key: str | None = None
    is_primary: bool = True
    config: dict[str, Any] | None = None


class RunWorkspaceSyncRequest(BaseModel):
    calendar: bool = True
    sheets: bool = True
    reconcile_goals: bool = False
    property_key: str | None = None
    account_id: int | None = None
    force: bool = False


class ReconcileGoalsRequest(BaseModel):
    property_key: str | None = None
    account_id: int | None = None


class TokenHealthSweepRequest(BaseModel):
    refresh_window_minutes: int = 30


class CreateWorkspaceCalendarRequest(BaseModel):
    summary: str = "Toolbox24 Growth OS Goals"
    time_zone: str = "UTC"
    account_id: int | None = None
    bind: bool = True


class CreateWorkspaceSheetRequest(BaseModel):
    title: str = "Toolbox24 Growth OS Master"
    account_id: int | None = None
    bind: bool = True
    sync_immediately: bool = True


@router.get("")
async def list_workspaces(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    container = get_container(request)
    items = await container.workspaces.list_accounts()
    return {"workspaces": items}


@router.post("")
async def create_oauth_workspace(
    body: CreateOAuthWorkspaceRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    container = get_container(request)
    acct = await container.workspaces.create_oauth_account(
        label=body.label,
        email_address=body.email_address,
        from_name=body.from_name,
        account_role=body.account_role,
        is_trial_account=body.is_trial_account,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return acct


@router.post("/dwd")
async def create_dwd_workspace(
    body: CreateDwdWorkspaceRequest,
    request: Request,
    principal: Principal = Depends(require_scope("admin:*")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    container = get_container(request)
    return await container.workspaces.create_dwd_account(
        label=body.label,
        email_address=body.email_address,
        from_name=body.from_name,
        service_account_json=body.service_account_json,
        account_role=body.account_role,
        is_trial_account=body.is_trial_account,
        actor_id=principal.sub,
        actor_scope="admin:*",
        correlation_id=corr_id,
    )


@router.get("/oauth/callback")
async def oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    corr_id: str = Depends(get_correlation_id),
) -> RedirectResponse:
    """Handle Google OAuth2 redirect, validate PKCE state, and redirect back to SPA."""
    if error:
        return RedirectResponse(
            url=f"/#/settings?tile=workspaces&oauth_error={quote(error)}", status_code=302
        )
    if not code or not state:
        return RedirectResponse(
            url="/#/settings?tile=workspaces&oauth_error=missing_code_or_state", status_code=302
        )

    container = get_container(request)
    try:
        acct = await container.workspaces.complete_oauth_callback(
            code=code, state=state, correlation_id=corr_id
        )
        return RedirectResponse(
            url=f"/#/settings?tile=workspaces&connected={acct['id']}", status_code=302
        )
    except WorkspaceAuthError as exc:
        return RedirectResponse(
            url=f"/#/settings?tile=workspaces&oauth_error={quote(str(exc)[:180])}",
            status_code=302,
        )


@router.get("/sync/status")
async def get_workspace_sync_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).workspace_sync.get_sync_status()


@router.get("/sync/discover")
async def discover_workspace_sync_resources(
    request: Request,
    account_id: int | None = Query(default=None),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).workspace_sync.discover_resources(account_id=account_id)


@router.put("/sync/bindings")
async def upsert_workspace_sync_binding(
    body: UpsertSyncBindingRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).workspace_sync.upsert_binding(
        binding_type=body.binding_type,
        workspace_account_id=body.workspace_account_id,
        external_id=body.external_id,
        property_key=body.property_key or "default",
        is_primary=body.is_primary,
        config=body.config,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.delete("/sync/bindings/{binding_id}")
async def delete_workspace_sync_binding(
    binding_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).workspace_sync.delete_binding(
        binding_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/sync/reconcile-goals")
async def reconcile_workspace_goals_from_sheet(
    request: Request,
    body: ReconcileGoalsRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or ReconcileGoalsRequest()
    return await get_container(request).workspace_sync.reconcile_goals_from_sheet(
        property_key=req.property_key,
        account_id=req.account_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/health-sweep")
async def run_workspace_token_health_sweep(
    request: Request,
    body: TokenHealthSweepRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or TokenHealthSweepRequest()
    return await get_container(request).workspaces.sweep_token_health(
        refresh_window_minutes=req.refresh_window_minutes,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/sync/run")
async def run_workspace_sync(
    request: Request,
    body: RunWorkspaceSyncRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or RunWorkspaceSyncRequest()
    return await get_container(request).workspace_sync.sync_ops(
        calendar=req.calendar,
        sheets=req.sheets,
        reconcile_goals=req.reconcile_goals,
        property_key=req.property_key,
        force=req.force,
        account_id=req.account_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/sync/create-calendar")
async def create_workspace_calendar(
    request: Request,
    body: CreateWorkspaceCalendarRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or CreateWorkspaceCalendarRequest()
    return await get_container(request).workspace_sync.create_calendar(
        summary=req.summary,
        time_zone=req.time_zone,
        account_id=req.account_id,
        bind=req.bind,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/sync/create-sheet")
async def create_workspace_sheet(
    request: Request,
    body: CreateWorkspaceSheetRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or CreateWorkspaceSheetRequest()
    return await get_container(request).workspace_sync.create_spreadsheet(
        title=req.title,
        account_id=req.account_id,
        bind=req.bind,
        sync_immediately=req.sync_immediately,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/{account_id}")
async def get_workspace(
    account_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).workspaces.get_account(account_id)


@router.patch("/{account_id}")
async def update_workspace(
    account_id: int,
    body: UpdateWorkspaceRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).workspaces.update_account_settings(
        account_id,
        warmup_phase=body.warmup_phase,
        daily_cap=body.daily_cap,
        status=body.status,
        account_role=body.account_role,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{account_id}/oauth/authorize-url")
async def get_oauth_authorize_url(
    account_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, str]:
    url = await get_container(request).workspaces.build_oauth_authorize_url(
        account_id, actor_id=principal.sub
    )
    return {"authorize_url": url}


@router.post("/{account_id}/test")
async def test_workspace_connection(
    account_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).workspaces.test_connection(account_id)


@router.post("/{account_id}/sync")
async def sync_workspace_inbox(
    account_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    container = get_container(request)
    acct = await container.workspaces.get_account(account_id)
    return await container.inbox.sync_account(
        account_label=str(acct["label"]),
        actor_id=principal.sub,
        correlation_id=corr_id,
    )


@router.delete("/{account_id}")
async def delete_workspace(
    account_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).workspaces.delete_account(
        account_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/{account_id}/threads")
async def list_workspace_threads(
    account_id: int,
    request: Request,
    folder: str = Query(default="inbox", pattern="^(inbox|sent|all)$"),
    q: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=50),
    page_token: str | None = Query(default=None),
    refresh: bool = Query(default=False),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).gmail.gmail_list_threads(
        account_id,
        folder=folder,
        query=q,
        max_results=limit,
        page_token=page_token,
        bypass_cache=refresh,
    )


@router.get("/{account_id}/threads/{thread_id}")
async def read_workspace_thread(
    account_id: int,
    thread_id: str,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).gmail.gmail_get_thread_formatted(account_id, thread_id)


@router.post("/{account_id}/threads/{thread_id}/read")
async def mark_workspace_thread_read(
    account_id: int,
    thread_id: str,
    body: MarkThreadReadRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).gmail.gmail_mark_thread_read(
        account_id, thread_id, unread=body.unread
    )


@router.post("/{account_id}/messages/send")
async def send_manual_email(
    account_id: int,
    body: SendManualEmailRequest,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).outreach.send_manual_email(
        account_id=account_id,
        to_email=body.to_email,
        subject=body.subject,
        body_text=body.body_text,
        gmail_thread_id=body.gmail_thread_id,
        in_reply_to=body.in_reply_to,
        references=body.references,
        include_unsubscribe=body.include_unsubscribe,
        override_warmup=body.override_warmup,
        idempotency_key=body.idempotency_key,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )
