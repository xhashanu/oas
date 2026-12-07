#!/usr/bin/env python3
"""
OAS Dashboard API - FastAPI routes for dashboard
"""

from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from oas.db import get_db, execute_raw, execute_scalar
from oas.auth import verify_dashboard_key
from oas.guardrails import get_warmup_status, check_daily_limits, TIER_LIMITS
from oas.config import settings
from oas.scheduler import get_scheduler_status
from oas.worker import get_worker_status, enqueue_job


router = APIRouter(prefix="/api/v1", tags=["dashboard"])


# ============================================================================
# WEBSOCKET FOR REAL-TIME UPDATES
# ============================================================================

class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
    
    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
    
    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
    
    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except:
                pass


manager = ConnectionManager()


@router.websocket("/ws/dashboard")
async def websocket_dashboard(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Keep connection alive
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


async def broadcast_update(event_type: str, data: dict):
    """Broadcast update to all connected dashboard clients."""
    await manager.broadcast({
        "type": event_type,
        "timestamp": datetime.utcnow().isoformat(),
        "payload": data,
    })


# ============================================================================
# PROSPECTS
# ============================================================================

class ProspectFilter(BaseModel):
    status: Optional[str] = "all"
    domain: Optional[str] = None
    source: Optional[str] = "all"
    limit: int = 50
    offset: int = 0


@router.get("/prospects")
async def list_prospects(
    status: str = Query("all"),
    domain: Optional[str] = None,
    source: str = Query("all"),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0),
    auth: str = Depends(verify_dashboard_key),
):
    where_clauses = []
    params = {"limit": limit, "offset": offset}
    
    if status != "all":
        where_clauses.append("status = :status")
        params["status"] = status
    if domain:
        where_clauses.append("domain LIKE :domain")
        params["domain"] = f"%{domain}%"
    if source != "all":
        where_clauses.append("source = :source")
        params["source"] = source
    
    where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    
    sql = f"""
        SELECT * FROM prospects
        {where_sql}
        ORDER BY priority DESC, created_at DESC
        LIMIT :limit OFFSET :offset
    """
    rows = await execute_raw(sql, params)
    
    # Total count
    count_sql = f"SELECT COUNT(*) as cnt FROM prospects {where_sql}"
    total = await execute_scalar(count_sql, {k: v for k, v in params.items() if k not in ["limit", "offset"]}) or 0
    
    return {
        "prospects": [dict(r) for r in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/prospects/{prospect_id}")
async def get_prospect(prospect_id: int, auth: str = Depends(verify_dashboard_key)):
    prospect = await execute_raw("SELECT * FROM prospects WHERE id = :id", {"id": prospect_id})
    if not prospect:
        raise HTTPException(404, "Prospect not found")
    
    p = dict(prospect[0])
    
    # Get related drafts
    drafts = await execute_raw("SELECT * FROM drafts WHERE prospect_id = :id ORDER BY step_number", {"id": prospect_id})
    
    # Get related replies
    replies = await execute_raw("SELECT * FROM replies WHERE prospect_id = :id ORDER BY received_at DESC", {"id": prospect_id})
    
    return {
        "prospect": p,
        "drafts": [dict(d) for d in drafts],
        "replies": [dict(r) for r in replies],
    }


# ============================================================================
# DRAFTS
# ============================================================================

@router.get("/drafts")
async def list_drafts(
    status: str = Query("pending"),
    limit: int = Query(50, le=200),
    auth: str = Depends(verify_dashboard_key),
):
    where = "WHERE d.status = :status" if status != "all" else ""
    params = {"status": status, "limit": limit} if status != "all" else {"limit": limit}
    
    sql = f"""
        SELECT d.*, p.domain, p.contact_email, p.target_toolbox_url, p.source
        FROM drafts d
        JOIN prospects p ON d.prospect_id = p.id
        {where}
        ORDER BY d.created_at DESC
        LIMIT :limit
    """
    rows = await execute_raw(sql, params)
    return {"drafts": [dict(r) for r in rows]}


@router.post("/drafts/{draft_id}/approve")
async def approve_draft(draft_id: int, actor: str = "owner", auth: str = Depends(verify_dashboard_key)):
    if actor not in ["owner", "auto-tier1"]:
        raise HTTPException(400, "Invalid actor")
    
    draft = await execute_raw("SELECT * FROM drafts WHERE id = :id", {"id": draft_id})
    if not draft:
        raise HTTPException(404, "Draft not found")
    
    d = dict(draft[0])
    if d["status"] != "pending":
        raise HTTPException(400, f"Draft status is {d['status']}")
    
    # Check warmup cap for auto-tier1
    if actor == "auto-tier1":
        warmup = await get_warmup_status()
        sent_today = await execute_scalar("""
            SELECT COUNT(*) FROM emails_sent 
            WHERE sender_domain = :domain AND date(sent_at) = date('now')
        """, {"domain": d["sender_domain"]}) or 0
        if sent_today >= warmup["daily_cap"]:
            raise HTTPException(400, "Daily warmup cap reached")
    
    await execute_raw("""
        UPDATE drafts SET status = 'approved', approved_at = CURRENT_TIMESTAMP, approved_by = :actor
        WHERE id = :id
    """, {"id": draft_id, "actor": actor})
    
    await broadcast_update("draft_approved", {"draft_id": draft_id, "actor": actor})
    return {"draft_id": draft_id, "status": "approved"}


@router.post("/drafts/{draft_id}/reject")
async def reject_draft(draft_id: int, reason: str, auth: str = Depends(verify_dashboard_key)):
    await execute_raw("UPDATE drafts SET status = 'rejected' WHERE id = :id", {"id": draft_id})
    await broadcast_update("draft_rejected", {"draft_id": draft_id, "reason": reason})
    return {"draft_id": draft_id, "status": "rejected", "reason": reason}


# ============================================================================
# REPLIES
# ============================================================================

@router.get("/replies")
async def list_replies(
    sentiment: Optional[str] = None,
    handled: Optional[bool] = None,
    limit: int = Query(50, le=200),
    auth: str = Depends(verify_dashboard_key),
):
    where_clauses = []
    params = {"limit": limit}
    
    if sentiment:
        where_clauses.append("sentiment = :sentiment")
        params["sentiment"] = sentiment
    if handled is not None:
        where_clauses.append("handled = :handled")
        params["handled"] = int(handled)
    
    where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    
    sql = f"""
        SELECT r.*, p.domain, p.target_toolbox_url
        FROM replies r
        JOIN prospects p ON r.prospect_id = p.id
        {where_sql}
        ORDER BY r.received_at DESC
        LIMIT :limit
    """
    rows = await execute_raw(sql, params)
    return {"replies": [dict(r) for r in rows]}


@router.post("/replies/{reply_id}/handle")
async def handle_reply(
    reply_id: int, 
    action: str, 
    notes: str = "",
    auth: str = Depends(verify_dashboard_key),
):
    valid_actions = ["suppress", "log_win", "invoke_updater", "draft_human_reply"]
    if action not in valid_actions:
        raise HTTPException(400, f"Invalid action. Must be one of: {valid_actions}")
    
    reply = await execute_raw("SELECT * FROM replies WHERE id = :id", {"id": reply_id})
    if not reply:
        raise HTTPException(404, "Reply not found")
    
    r = dict(reply[0])
    
    if action == "suppress":
        await execute_raw("""
            INSERT OR IGNORE INTO suppression_list (email_or_domain, reason, source)
            VALUES (:email, 'opt_out', 'reply')
        """, {"email": r["from_email"]})
    
    elif action == "log_win":
        await execute_raw("UPDATE prospects SET status = 'won' WHERE id = :id", {"id": r["prospect_id"]})
    
    elif action == "invoke_updater":
        # Enqueue deploy_pr job
        await enqueue_job("deploy_pr", {
            "title": f"Partner suggestion from {r['from_email']}",
            "description": notes or r["suggested_site_change"] or r["body"],
            "branch_name": f"feature/partner-suggestion-{reply_id}",
            "affected_urls": [r.get("target_toolbox_url", "")],
            "change_type": "content",
        })
    
    elif action == "draft_human_reply":
        # Just mark for human review
        pass
    
    await execute_raw("""
        UPDATE replies SET handled = 1, handled_at = CURRENT_TIMESTAMP, handled_by = :actor
        WHERE id = :id
    """, {"id": reply_id, "actor": "dashboard"})
    
    await broadcast_update("reply_handled", {"reply_id": reply_id, "action": action})
    return {"reply_id": reply_id, "action": action, "status": "handled"}


# ============================================================================
# METRICS
# ============================================================================

@router.get("/metrics")
async def get_metrics(period_days: int = Query(7, ge=1, le=90), auth: str = Depends(verify_dashboard_key)):
    period = f"-{period_days} days"
    
    sql = """
        SELECT 
            (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', :period)) as drafts_created,
            (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :period)) as emails_sent,
            (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', :period)) as replies_received,
            (SELECT COUNT(*) FROM replies WHERE sentiment = 'positive' AND received_at > datetime('now', :period)) as links_won,
            (SELECT COUNT(*) FROM emails_sent WHERE bounced = 1 AND sent_at > datetime('now', :period)) * 1.0 / 
                NULLIF((SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :period)), 0) as bounce_rate,
            (SELECT COUNT(*) FROM suppression_list WHERE reason = 'opt_out' AND created_at > datetime('now', :period)) as opt_outs
    """
    row = await execute_raw(sql, {"period": period})
    
    # 28-day comparison
    period28 = "-28 days"
    row28 = await execute_raw(sql, {"period": period28})
    
    current = dict(row[0]) if row else {}
    previous = dict(row28[0]) if row28 else {}
    
    return {
        "period_days": period_days,
        "current": current,
        "previous_28d": previous,
        "deltas": {
            k: (current.get(k, 0) - previous.get(k, 0)) if isinstance(current.get(k), (int, float)) and isinstance(previous.get(k), (int, float)) else None
            for k in current.keys()
        },
    }


# ============================================================================
# JOBS
# ============================================================================

@router.get("/jobs")
async def list_jobs(
    status: str = Query("all"),
    limit: int = Query(20, le=100),
    auth: str = Depends(verify_dashboard_key),
):
    where = ""
    params = {"limit": limit}
    if status != "all":
        where = "WHERE status = :status"
        params["status"] = status
    
    sql = f"""
        SELECT * FROM job_queue
        {where}
        ORDER BY priority DESC, scheduled_at ASC
        LIMIT :limit
    """
    rows = await execute_raw(sql, params)
    return {"jobs": [dict(r) for r in rows]}


@router.get("/jobs/{job_id}")
async def get_job(job_id: int, auth: str = Depends(verify_dashboard_key)):
    job = await execute_raw("SELECT * FROM job_queue WHERE id = :id", {"id": job_id})
    if not job:
        raise HTTPException(404, "Job not found")
    return dict(job[0])


# ============================================================================
# WARMUP
# ============================================================================

@router.get("/warmup")
async def get_warmup(auth: str = Depends(verify_dashboard_key)):
    warmup = await get_warmup_status()
    limits = await check_daily_limits()
    return {**warmup, **limits}


# ============================================================================
# CONFIG
# ============================================================================

@router.get("/config")
async def get_config(auth: str = Depends(verify_dashboard_key)):
    return TIER_LIMITS


class ConfigUpdate(BaseModel):
    tier1_max_drafts_per_day: Optional[int] = None
    tier1_max_pages_per_pr: Optional[int] = None
    tier1_warmup_week1_cap: Optional[int] = None
    tier1_warmup_week2_cap: Optional[int] = None
    tier1_warmup_week3_cap: Optional[int] = None
    tier1_require_approval_for_send: Optional[bool] = None


@router.put("/config")
async def update_config(config: ConfigUpdate, auth: str = Depends(verify_dashboard_key)):
    # Update settings (in production, persist to config file)
    updates = config.model_dump(exclude_unset=True)
    for key, value in updates.items():
        if hasattr(settings, key.upper()):
            setattr(settings, key.upper(), value)
    
    await broadcast_update("config_updated", updates)
    return {"status": "updated", "changes": updates}


# ============================================================================
# HEALTH / OVERVIEW
# ============================================================================

@router.get("/overview")
async def get_overview(auth: str = Depends(verify_dashboard_key)):
    """Get dashboard overview data."""
    
    # Metrics
    metrics = await get_metrics(7, auth)
    
    # Queue status
    scheduler_status = get_scheduler_status()
    worker_status = get_worker_status()
    
    # Pending actions
    pending_drafts = await execute_scalar("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") or 0
    unhandled_replies = await execute_scalar("SELECT COUNT(*) FROM replies WHERE handled = 0") or 0
    
    # Warmup
    warmup = await get_warmup_status()
    
    return {
        "metrics": metrics["current"],
        "scheduler": scheduler_status,
        "workers": worker_status,
        "pending_actions": {
            "drafts_awaiting_approval": pending_drafts,
            "unhandled_replies": unhandled_replies,
        },
        "warmup": warmup,
        "timestamp": datetime.utcnow().isoformat(),
    }


@router.post("/send-test-telegram")
async def send_test_telegram(message: str = "Test from OAS Dashboard", auth: str = Depends(verify_dashboard_key)):
    from oas.utils.telegram import send_telegram_message
    await send_telegram_message(message)
    return {"status": "sent"}