"""Multi-funnel backlink discovery, approval, manual handoff, Brand Kit, and proof screenshot routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from oas.domain.errors import PolicyDeniedError, ValidationError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/backlinks", tags=["backlinks"])


class DiscoverFunnelRequest(BaseModel):
    funnel: str
    seed_topic: str = Field(default="online converter utilities", min_length=2, max_length=200)
    limit: int = Field(default=8, ge=1, le=25)
    tool_slug: str | None = Field(default=None, max_length=120)
    discovery_source: Literal["auto", "search", "browser_use"] = "auto"


class PrepareActionRequest(BaseModel):
    funnel: str
    action_type: str
    target_url: str
    payload: dict[str, Any] = Field(default_factory=dict)
    prospect_id: int | None = None
    tool_slug: str | None = Field(default=None, max_length=120)
    site_type: str | None = Field(default=None, max_length=64)
    post_content: dict[str, Any] | None = None


class UpdateActionPayloadRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


class RefreshActionPayloadRequest(BaseModel):
    regenerate: bool = True
    site_type: str | None = Field(default=None, max_length=64)
    post_content: dict[str, Any] | None = None


class BulkRefreshPayloadsRequest(BaseModel):
    action_ids: list[int] | None = None
    funnel: str | None = None
    only_legacy_v1: bool = False
    regenerate: bool = False
    limit: int = Field(default=200, ge=1, le=500)


class StartOverActionRequest(BaseModel):
    target_status: Literal["pending_approval", "approved"] = "pending_approval"
    regenerate_payload: bool = True
    clear_domain_session: bool = False
    enqueue_execution: bool = False
    site_type: str | None = Field(default=None, max_length=64)


class RetryFailedBacklinksRequest(BaseModel):
    action_ids: list[int] | None = None
    funnel: str | None = None
    include_approved: bool = True
    execute_now: bool = False


class RunBacklinkAutomationRequest(BaseModel):
    funnels: list[str] | None = None
    seed_topic: str = Field(default="online converter utilities", min_length=2, max_length=200)
    tool_slug: str | None = Field(default=None, max_length=120)
    limit_per_funnel: int = Field(default=5, ge=1, le=25)
    discovery_source: Literal["auto", "search", "browser_use"] = "auto"
    preview_new: bool | None = None
    approve_eligible: bool = False
    execute_approved: bool | None = None
    retry_failed: bool = False


class FreeBrowseRequest(BaseModel):
    queries: list[str] | None = None
    seed_urls: list[str] | None = None
    target_url: str | None = None
    task_prompt: str | None = Field(default=None, max_length=1500)
    limit: int = Field(default=10, ge=1, le=30)


class ApproveBacklinkRequest(BaseModel):
    payload: dict[str, Any] | None = None
    enqueue_execution: bool = True


class RejectBacklinkRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


class CompleteManualRequest(BaseModel):
    result_url: str | None = None
    rel_attribute: Literal["dofollow", "nofollow", "canonical", "ugc"] | None = None
    notes: str | None = Field(default=None, max_length=500)


class HandoffCompleteRequest(BaseModel):
    auto_resume: bool = True


class ResumeBacklinkRequest(BaseModel):
    enqueue_execution: bool = False


class BulkBacklinkActionRequest(BaseModel):
    action_ids: list[int] = Field(min_length=1, max_length=100)
    operation: Literal["approve", "reject", "verify", "retry"]
    reason: str | None = Field(default=None, max_length=200)


class UpdateBrandKitRequest(BaseModel):
    site_name: str | None = None
    site_url: str | None = None
    tagline: str | None = Field(default=None, max_length=120)
    short_description: str | None = Field(default=None, max_length=600)
    long_description: str | None = Field(default=None, max_length=2500)
    categories: list[str] | None = None
    founder_name: str | None = None
    founder_bio: str | None = Field(default=None, max_length=800)
    support_email: str | None = None
    handle: str | None = Field(default=None, max_length=80)
    pricing_model: str | None = Field(default=None, max_length=80)
    location: str | None = Field(default=None, max_length=120)
    github_url: str | None = None
    twitter_url: str | None = None
    linkedin_url: str | None = None
    youtube_url: str | None = None
    discord_url: str | None = None


@router.get("/stats")
async def get_backlinks_stats(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).backlinks.get_stats()


@router.get("/actions")
async def list_backlink_actions(
    request: Request,
    funnel: str = Query(default="all"),
    status: str = Query(default="all"),
    action_type: str = Query(default="all"),
    rel_attribute: str = Query(default="all"),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).backlinks.list_actions(
        funnel=funnel,
        status=status,
        action_type=action_type,
        rel_attribute=rel_attribute,
        search=search,
        limit=limit,
        offset=offset,
    )
    return {"actions": items, "total": total, "limit": limit, "offset": offset}


@router.post("/discover")
async def discover_funnel_opportunities(
    body: DiscoverFunnelRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.discover_funnel(
        funnel=body.funnel,
        seed_topic=body.seed_topic,
        limit=body.limit,
        tool_slug=body.tool_slug,
        discovery_source=body.discovery_source,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions")
async def prepare_backlink_action(
    body: PrepareActionRequest,
    request: Request,
    principal: Principal = Depends(require_scope("prospects:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    merged_payload = dict(body.payload)
    if body.site_type:
        merged_payload["site_type"] = body.site_type
    if body.post_content is not None:
        raw_content = merged_payload.get("content")
        content_block = dict(raw_content) if isinstance(raw_content, dict) else {}
        content_block["post_content"] = dict(body.post_content)
        merged_payload["content"] = content_block
    return await get_container(request).backlinks.create_manual_action(
        funnel=body.funnel,
        action_type=body.action_type,
        target_url=body.target_url,
        payload=merged_payload,
        prospect_id=body.prospect_id,
        tool_slug=body.tool_slug,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/refresh-payloads")
async def refresh_old_backlink_payloads(
    body: BulkRefreshPayloadsRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.refresh_old_payloads(
        action_ids=body.action_ids,
        funnel=body.funnel,
        only_legacy_v1=body.only_legacy_v1,
        regenerate=body.regenerate,
        limit=body.limit,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/actions/{action_id}")
async def get_backlink_action(
    action_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).backlinks.get_action(action_id)


@router.patch("/actions/{action_id}/payload")
async def update_backlink_action_payload(
    action_id: int,
    body: UpdateActionPayloadRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.update_action_payload(
        action_id,
        body.payload,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/refresh-payload")
async def refresh_backlink_action_payload(
    action_id: int,
    body: RefreshActionPayloadRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.refresh_action_payload(
        action_id,
        regenerate=body.regenerate,
        site_type=body.site_type,
        post_content=body.post_content,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/start-over")
async def start_over_backlink_action(
    action_id: int,
    body: StartOverActionRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    if (body.target_status == "approved" or body.enqueue_execution) and (
        "outreach:approve" not in principal.scopes and "admin:*" not in principal.scopes
    ):
        raise PolicyDeniedError(
            "OWNER_APPROVAL_REQUIRED",
            "Scope outreach:approve is required to approve or enqueue on start-over",
        )
    return await get_container(request).backlinks.start_over_action(
        action_id,
        target_status=body.target_status,
        regenerate_payload=body.regenerate_payload,
        clear_domain_session=body.clear_domain_session,
        enqueue_execution=body.enqueue_execution,
        site_type=body.site_type,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/preview")
async def preview_backlink_action(
    action_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.prepare_browser_preview(
        action_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/approve")
async def approve_backlink_action(
    action_id: int,
    request: Request,
    body: ApproveBacklinkRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.approve_action(
        action_id,
        payload_override=body.payload if body else None,
        enqueue_execution=body.enqueue_execution if body else True,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/reject")
async def reject_backlink_action(
    action_id: int,
    request: Request,
    body: RejectBacklinkRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.reject_action(
        action_id,
        reason=body.reason if body else None,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/complete-manual")
async def complete_manual_backlink_action(
    action_id: int,
    request: Request,
    body: CompleteManualRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.complete_manual_submission(
        action_id,
        result_url=body.result_url if body else None,
        rel_attribute=body.rel_attribute if body else None,
        notes=body.notes if body else None,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/execute")
async def execute_backlink_action(
    action_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.execute_action(
        action_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/handoff-browser", status_code=202)
async def start_handoff_browser(
    action_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.start_interactive_handoff(
        action_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/handoff-complete")
async def complete_handoff_browser(
    action_id: int,
    request: Request,
    body: HandoffCompleteRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.complete_interactive_handoff(
        action_id,
        auto_resume=body.auto_resume if body else True,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/actions/{action_id}/resume")
async def resume_backlink_action(
    action_id: int,
    request: Request,
    body: ResumeBacklinkRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.resume_action(
        action_id,
        enqueue_execution=body.enqueue_execution if body else False,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.get("/actions/{action_id}/credentials")
async def reveal_backlink_credentials(
    action_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.reveal_portal_credentials(
        action_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.delete("/sessions/{domain}")
async def clear_backlink_domain_session(
    domain: str,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.clear_domain_session(
        domain,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/retry-failed")
async def retry_failed_backlinks(
    request: Request,
    body: RetryFailedBacklinksRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or RetryFailedBacklinksRequest()
    return await get_container(request).backlinks.retry_failed_actions(
        action_ids=payload.action_ids,
        funnel=payload.funnel,
        include_approved=payload.include_approved,
        execute_now=payload.execute_now,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/automate")
async def run_backlink_automation(
    request: Request,
    body: RunBacklinkAutomationRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or RunBacklinkAutomationRequest()
    return await get_container(request).backlinks.run_automation_cycle(
        funnels=payload.funnels,
        seed_topic=payload.seed_topic,
        tool_slug=payload.tool_slug,
        limit_per_funnel=payload.limit_per_funnel,
        discovery_source=payload.discovery_source,
        preview_new=payload.preview_new,
        approve_eligible=payload.approve_eligible,
        execute_approved=payload.execute_approved,
        retry_failed=payload.retry_failed,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/browse")
async def browse_free_backlinks(
    body: FreeBrowseRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).backlinks.browse_free(
        queries=body.queries,
        seed_urls=body.seed_urls,
        target_url=body.target_url,
        task_prompt=body.task_prompt,
        limit=body.limit,
    )


@router.post("/actions/{action_id}/verify")
async def verify_backlink_action(
    action_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).discovery.verify_backlink_action_link(
        action_id,
        force=True,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/actions/bulk")
async def bulk_backlink_actions(
    body: BulkBacklinkActionRequest,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    container = get_container(request)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for aid in body.action_ids:
        try:
            if body.operation == "approve":
                res = await container.backlinks.approve_action(
                    aid,
                    enqueue_execution=True,
                    actor_id=principal.sub,
                    actor_scopes=principal.scopes,
                    correlation_id=corr_id,
                )
            elif body.operation == "reject":
                res = await container.backlinks.reject_action(
                    aid,
                    reason=body.reason,
                    actor_id=principal.sub,
                    actor_scope=",".join(sorted(principal.scopes)),
                    correlation_id=corr_id,
                )
            elif body.operation == "retry":
                retry_res = await container.backlinks.retry_failed_actions(
                    action_ids=[aid],
                    include_approved=True,
                    execute_now=True,
                    actor_id=principal.sub,
                    actor_scopes=principal.scopes,
                    correlation_id=corr_id,
                )
                if retry_res["errors"]:
                    raise RuntimeError(retry_res["errors"][0]["error"])
                res = retry_res
            else:
                res = await container.discovery.verify_backlink_action_link(
                    aid,
                    force=True,
                    actor_id=principal.sub,
                    actor_scope=",".join(sorted(principal.scopes)),
                    correlation_id=corr_id,
                )
            results.append({"id": aid, "ok": True, "result": res})
        except Exception as exc:
            errors.append({"id": aid, "ok": False, "error": str(exc)})
    return {"processed": len(results), "failed": len(errors), "results": results, "errors": errors}


@router.get("/actions/{action_id}/screenshot")
async def get_backlink_action_screenshot(
    action_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> FileResponse:
    """Serve proof screenshot exclusively with dashboard:read auth and strict path containment."""
    shot_path = await get_container(request).backlinks.get_screenshot_file(action_id)
    return FileResponse(path=shot_path, media_type="image/png", filename=shot_path.name)


@router.get("/brand-kit")
async def get_brand_kit(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).backlinks.get_brand_kit()


@router.put("/brand-kit")
async def update_brand_kit(
    body: UpdateBrandKitRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    updates = body.model_dump(exclude_unset=True)
    return await get_container(request).backlinks.update_brand_kit(
        updates,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/brand-kit/assets")
async def upload_brand_kit_asset(
    request: Request,
    kind: Literal["logo", "screenshot"] = Query(...),
    file: UploadFile = File(...),
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    data = await file.read()
    if not data:
        raise ValidationError("Uploaded file is empty")
    return await get_container(request).backlinks.save_brand_kit_asset(
        kind=kind,
        filename=file.filename or f"{kind}.png",
        data=data,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/brand-kit/assets/{filename}")
async def get_brand_kit_asset(
    filename: str,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> FileResponse:
    path = get_container(request).backlinks.resolve_brand_kit_asset(filename)
    return FileResponse(path=path, filename=path.name)


@router.post("/actions/{action_id}/funnel-check")
async def run_backlink_funnel_check(
    action_id: int,
    request: Request,
    phase: Literal["preflight", "post"] = Query("post"),
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    c = get_container(request)
    if phase == "preflight":
        return await c.funnel_checker.check_funnel_preflight(action_id)
    return await c.funnel_checker.verify_live_backlink_dom(action_id)


@router.post("/funnel-check/sweep")
async def sweep_backlink_funnel_checks(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).funnel_checker.run_sweep(limit=limit)
