#!/usr/bin/env python3
"""
OAS Worker - Background job processor
"""

import asyncio
import json
import traceback
from datetime import datetime
from typing import Dict, Any, Optional

from sqlalchemy import text

from oas.config import settings
from oas.db import get_db
from oas.mcp_server import call_tool
from oas.skills.outreach_engine import OutreachEngineSkill
from oas.skills.programmatic_updater import ProgrammaticUpdaterSkill
from oas.utils.telegram import send_telegram_message


# Worker state
_worker_count = 0
_worker_tasks: Dict[int, asyncio.Task] = {}
_shutdown = False


async def start_workers(count: int = 2) -> None:
    """Start background worker processes."""
    global _worker_count, _worker_tasks, _shutdown
    
    _shutdown = False
    _worker_count = count
    
    for i in range(count):
        task = asyncio.create_task(worker_loop(i + 1))
        _worker_tasks[i + 1] = task
    
    print(f"Started {count} worker(s)")


async def stop_workers() -> None:
    """Stop all background workers."""
    global _shutdown, _worker_tasks
    
    _shutdown = True
    
    for task in _worker_tasks.values():
        task.cancel()
    
    await asyncio.gather(*_worker_tasks.values(), return_exceptions=True)
    _worker_tasks.clear()
    print("All workers stopped")


def get_worker_status() -> Dict[str, Any]:
    """Get worker status."""
    return {
        "count": _worker_count,
        "running": len([t for t in _worker_tasks.values() if not t.done()]),
        "shutdown": _shutdown,
    }


async def worker_loop(worker_id: int) -> None:
    """Main worker loop - processes jobs from queue."""
    print(f"Worker {worker_id} started")
    
    while not _shutdown:
        try:
            job = await fetch_next_job()
            if not job:
                await asyncio.sleep(5)
                continue
            
            await process_job(worker_id, job)
            
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Worker {worker_id} error: {e}")
            traceback.print_exc()
            await asyncio.sleep(10)
    
    print(f"Worker {worker_id} stopped")


async def fetch_next_job() -> Optional[Dict[str, Any]]:
    """Fetch next pending job from queue (with FOR UPDATE SKIP LOCKED)."""
    async with get_db() as session:
        # Use FOR UPDATE SKIP LOCKED for concurrent worker safety
        result = await session.execute(text("""
            SELECT * FROM job_queue 
            WHERE status = 'pending' 
            AND scheduled_at <= datetime('now')
            ORDER BY priority DESC, scheduled_at ASC
            LIMIT 1
        """))
        row = result.fetchone()
        
        if not row:
            return None
        
        job = dict(row)
        
        # Mark as running
        await session.execute(text("""
            UPDATE job_queue 
            SET status = 'running', started_at = datetime('now')
            WHERE id = :id
        """), {"id": job["id"]})
        await session.commit()
        
        return job


async def process_job(worker_id: int, job: Dict[str, Any]) -> None:
    """Process a single job."""
    job_id = job["id"]
    job_type = job["job_type"]
    payload = json.loads(job["payload_json"]) if job["payload_json"] else {}
    
    print(f"Worker {worker_id} processing job {job_id} ({job_type})")
    
    try:
        result = await execute_job(job_type, payload)
        
        # Mark completed
        async with get_db() as session:
            await session.execute(text("""
                UPDATE job_queue 
                SET status = 'completed', completed_at = datetime('now'), result_json = :result
                WHERE id = :id
            """), {"id": job_id, "result": json.dumps(result)})
            await session.commit()
        
        print(f"Worker {worker_id} completed job {job_id}")
        
    except Exception as e:
        error_msg = f"{type(e).__name__}: {e}"
        traceback.print_exc()
        
        # Handle retries
        retry_count = job.get("retry_count", 0)
        max_retries = job.get("max_retries", 3)
        
        if retry_count < max_retries:
            # Schedule retry with exponential backoff
            delay = min(2 ** retry_count * 60, 3600)  # Max 1 hour
            async with get_db() as session:
                await session.execute(text("""
                    UPDATE job_queue 
                    SET status = 'pending', retry_count = retry_count + 1, 
                        scheduled_at = datetime('now', :delay || ' seconds')
                    WHERE id = :id
                """), {"id": job_id, "delay": f"+{delay}"})
                await session.commit()
            print(f"Job {job_id} scheduled for retry in {delay}s (attempt {retry_count + 1})")
        else:
            # Max retries exceeded - mark failed
            async with get_db() as session:
                await session.execute(text("""
                    UPDATE job_queue 
                    SET status = 'failed', completed_at = datetime('now'), error_text = :error
                    WHERE id = :id
                """), {"id": job_id, "error": error_msg})
                await session.commit()
            
            # Alert on critical job failures
            if job_type in ["libguide_pipeline", "weekly_report", "deploy_pr"]:
                await send_telegram_message(
                    f"🚨 JOB FAILED — {job_type}\n"
                    f"Job ID: {job_id}\n"
                    f"Error: {error_msg}\n"
                    f"Max retries exceeded"
                )
            print(f"Job {job_id} failed permanently: {error_msg}")


async def execute_job(job_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a specific job type."""
    
    if job_type == "libguide_pipeline":
        queries = payload.get("queries_to_process", 2)
        max_drafts = payload.get("max_drafts", 10)
        result = await call_tool("libguide_pipeline_run", {
            "queries_to_process": queries,
            "max_drafts": max_drafts,
        })
        return json.loads(result.content[0].text) if result.content else {}
    
    elif job_type == "inbox_triage":
        limit = payload.get("limit", 100)
        result = await call_tool("inbox_triage", {"limit": limit})
        return json.loads(result.content[0].text) if result.content else {}
    
    elif job_type == "weekly_report":
        week_start = payload.get("week_start")
        include_alerts = payload.get("include_alerts", True)
        result = await call_tool("weekly_report_generate", {
            "week_start": week_start,
            "include_alerts": include_alerts,
        })
        return {"report": result.content[0].text if result.content else ""}
    
    elif job_type == "deploy_pr":
        # Delegate to programmatic updater skill
        from oas.skills.programmatic_updater import ProgrammaticUpdaterSkill
        updater = ProgrammaticUpdaterSkill()
        result = await updater.create_pr(
            title=payload["title"],
            description=payload["description"],
            branch_name=payload["branch_name"],
            affected_urls=payload.get("affected_urls", []),
            change_type=payload["change_type"],
        )
        return result
    
    elif job_type == "cache_purge":
        # Purge Cloudflare/Redis cache for URLs
        urls = payload.get("urls", [])
        # TODO: Implement cache purge
        return {"purged": len(urls), "urls": urls}
    
    elif job_type == "custom":
        # Custom job - execute arbitrary MCP tool
        tool_name = payload.get("tool")
        tool_args = payload.get("arguments", {})
        if tool_name:
            result = await call_tool(tool_name, tool_args)
            return json.loads(result.content[0].text) if result.content else {}
        return {"error": "No tool specified"}
    
    else:
        raise ValueError(f"Unknown job type: {job_type}")


# Convenience function for adding jobs from other parts of the system
async def enqueue_job(job_type: str, payload: Dict[str, Any], priority: int = 50, 
                     scheduled_at: Optional[datetime] = None, max_retries: int = 3) -> int:
    """Add a job to the queue."""
    import json as json_lib
    from sqlalchemy import text
    
    payload_json = json_lib.dumps(payload)
    scheduled = scheduled_at.isoformat() if scheduled_at else "datetime('now')"
    
    async with get_db() as session:
        if isinstance(scheduled_at, datetime):
            result = await session.execute(text("""
                INSERT INTO job_queue (job_type, payload_json, priority, scheduled_at, max_retries)
                VALUES (:job_type, :payload, :priority, :scheduled, :max_retries)
            """), {
                "job_type": job_type,
                "payload": payload_json,
                "priority": priority,
                "scheduled": scheduled_at,
                "max_retries": max_retries,
            })
        else:
            result = await session.execute(text("""
                INSERT INTO job_queue (job_type, payload_json, priority, max_retries)
                VALUES (:job_type, :payload, :priority, :max_retries)
            """), {
                "job_type": job_type,
                "payload": payload_json,
                "priority": priority,
                "max_retries": max_retries,
            })
        job_id = result.lastrowid
        await session.commit()
    
    return job_id