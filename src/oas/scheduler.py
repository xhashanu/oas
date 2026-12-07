#!/usr/bin/env python3
"""
OAS Scheduler - apscheduler for recurring jobs
"""

import asyncio
from datetime import datetime, time
from typing import Dict, Any, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from oas.config import settings
from oas.db import get_db, execute_raw
from oas.mcp_server import call_tool
from oas.guardrails import advance_warmup_phase
from oas.skills.executive_reporting import ExecutiveReportingSkill
from oas.utils.telegram import send_telegram_message


scheduler: Optional[AsyncIOScheduler] = None
reporting_skill = ExecutiveReportingSkill(settings.OPS_DIR)


async def start_scheduler() -> None:
    """Start the background scheduler."""
    global scheduler
    
    if scheduler and scheduler.running:
        return
    
    scheduler = AsyncIOScheduler(timezone="UTC")
    
    # Daily libguide pipeline - 02:00 UTC
    scheduler.add_job(
        run_libguide_pipeline,
        CronTrigger(hour=2, minute=0, timezone="UTC"),
        id="libguide_pipeline",
        name="Daily LibGuide Pipeline",
        max_instances=1,
        misfire_grace_time=3600,
    )
    
    # Inbox triage - every 4 hours during IST business hours (09:00-21:00 IST = 03:30-15:30 UTC)
    scheduler.add_job(
        run_inbox_triage,
        CronTrigger(hour="3,7,11,15", minute=30, timezone="UTC"),
        id="inbox_triage",
        name="Inbox Triage",
        max_instances=1,
        misfire_grace_time=1800,
    )
    
    # Weekly report - Monday 10:00 IST (04:30 UTC)
    scheduler.add_job(
        run_weekly_report,
        CronTrigger(day_of_week="mon", hour=4, minute=30, timezone="UTC"),
        id="weekly_report",
        name="Weekly Growth Report",
        max_instances=1,
        misfire_grace_time=7200,
    )
    
    # Warmup phase check - daily 00:05 UTC
    scheduler.add_job(
        check_warmup_advancement,
        CronTrigger(hour=0, minute=5, timezone="UTC"),
        id="warmup_check",
        name="Warmup Phase Check",
        max_instances=1,
    )
    
    # Metrics snapshot - hourly
    scheduler.add_job(
        record_metrics_snapshot,
        IntervalTrigger(hours=1),
        id="metrics_snapshot",
        name="Hourly Metrics Snapshot",
        max_instances=1,
    )
    
    # Cleanup old drafts - daily 03:00 UTC
    scheduler.add_job(
        cleanup_old_drafts,
        CronTrigger(hour=3, minute=0, timezone="UTC"),
        id="cleanup_drafts",
        name="Cleanup Old Drafts",
        max_instances=1,
    )
    
    scheduler.start()
    print(f"Scheduler started with {len(scheduler.get_jobs())} jobs")


async def stop_scheduler() -> None:
    """Stop the background scheduler."""
    global scheduler
    if scheduler and scheduler.running:
        scheduler.shutdown(wait=True)
        print("Scheduler stopped")


def get_scheduler_status() -> Dict[str, Any]:
    """Get current scheduler status."""
    if not scheduler:
        return {"running": False, "jobs": [], "active_jobs": 0}
    
    jobs = []
    for job in scheduler.get_jobs():
        jobs.append({
            "id": job.id,
            "name": job.name,
            "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
            "trigger": str(job.trigger),
        })
    
    return {
        "running": scheduler.running,
        "jobs": jobs,
        "active_jobs": len([j for j in jobs if j["next_run"]]),
    }


# ============================================================================
# JOB FUNCTIONS
# ============================================================================

async def run_libguide_pipeline() -> None:
    """Run the daily libguide broken-link discovery pipeline."""
    print("Starting libguide_pipeline job")
    
    try:
        # Add job to queue for tracking
        from oas.db import get_db
        from sqlalchemy import text
        async with get_db() as session:
            await session.execute(text("""
                INSERT INTO job_queue (job_type, payload_json, priority, status)
                VALUES ('libguide_pipeline', '{}', 80, 'running')
            """))
            job_id = (await session.execute(text("SELECT last_insert_rowid()"))).scalar()
            await session.commit()
        
        # Execute via MCP tool
        result = await call_tool("libguide_pipeline_run", {
            "queries_to_process": 2,
            "max_drafts": 10,
        })
        
        # Update job status
        async with get_db() as session:
            await session.execute(text("""
                UPDATE job_queue SET status = 'completed', completed_at = CURRENT_TIMESTAMP, result_json = :result
                WHERE id = :id
            """), {"id": job_id, "result": result.content[0].text if result.content else "{}"})
            await session.commit()
        
        # Send Telegram notification if drafts created
        import json
        result_data = json.loads(result.content[0].text) if result.content else {}
        drafts_created = result_data.get("drafts_created", 0)
        
        if drafts_created > 0:
            await send_telegram_message(
                f"📋 LibGuide pipeline completed\n"
                f"Queries processed: {result_data.get('queries_processed', 0)}\n"
                f"New prospects: {result_data.get('prospects_new', 0)}\n"
                f"Drafts created: {drafts_created}\n"
                f"Saved to: {result_data.get('saved_to', 'N/A')}"
            )
        
        print(f"libguide_pipeline completed: {drafts_created} drafts created")
        
    except Exception as e:
        print(f"libguide_pipeline failed: {e}")
        # Update job as failed
        try:
            async with get_db() as session:
                await session.execute(text("""
                    UPDATE job_queue SET status = 'failed', completed_at = CURRENT_TIMESTAMP, error_text = :error
                    WHERE id = :id
                """), {"id": job_id, "error": str(e)})
                await session.commit()
        except:
            pass
        
        await send_telegram_message(f"🚨 ALERT — LibGuide pipeline failed\nError: {e}")


async def run_inbox_triage() -> None:
    """Run inbox triage to fetch and classify replies."""
    print("Starting inbox_triage job")
    
    try:
        async with get_db() as session:
            await session.execute(text("""
                INSERT INTO job_queue (job_type, payload_json, priority, status)
                VALUES ('inbox_triage', '{}', 70, 'running')
            """))
            job_id = (await session.execute(text("SELECT last_insert_rowid()"))).scalar()
            await session.commit()
        
        result = await call_tool("inbox_triage", {"limit": 100})
        
        async with get_db() as session:
            await session.execute(text("""
                UPDATE job_queue SET status = 'completed', completed_at = CURRENT_TIMESTAMP, result_json = :result
                WHERE id = :id
            """), {"id": job_id, "result": result.content[0].text if result.content else "{}"})
            await session.commit()
        
        # Check for unhandled replies that need attention
        unhandled = await execute_raw("SELECT COUNT(*) as cnt FROM replies WHERE handled = 0")
        count = unhandled[0]["cnt"] if unhandled else 0
        
        if count > 0:
            await send_telegram_message(
                f"📬 Inbox triage completed\n"
                f"Unhandled replies needing attention: {count}\n"
                f"Run /reply to process"
            )
        
        print(f"inbox_triage completed, {count} unhandled replies")
        
    except Exception as e:
        print(f"inbox_triage failed: {e}")
        await send_telegram_message(f"🚨 ALERT — Inbox triage failed\nError: {e}")


async def run_weekly_report() -> None:
    """Generate and send weekly growth brief."""
    print("Starting weekly_report job")
    
    try:
        from datetime import date, timedelta
        week_start = (date.today() - timedelta(days=date.today().weekday())).isoformat()
        
        async with get_db() as session:
            await session.execute(text("""
                INSERT INTO job_queue (job_type, payload_json, priority, status)
                VALUES ('weekly_report', :payload, 90, 'running')
            """), {"payload": f'{{"week_start": "{week_start}"}}'})
            job_id = (await session.execute(text("SELECT last_insert_rowid()"))).scalar()
            await session.commit()
        
        result = await call_tool("weekly_report_generate", {
            "week_start": week_start,
            "include_alerts": True,
        })
        
        async with get_db() as session:
            await session.execute(text("""
                UPDATE job_queue SET status = 'completed', completed_at = CURRENT_TIMESTAMP, result_json = :result
                WHERE id = :id
            """), {"id": job_id, "result": result.content[0].text if result.content else "{}"})
            await session.commit()
        
        # Send report via Telegram
        report_text = result.content[0].text if result.content else "Report generated"
        await send_telegram_message(report_text)
        
        print("weekly_report completed and sent")
        
    except Exception as e:
        print(f"weekly_report failed: {e}")
        await send_telegram_message(f"🚨 ALERT — Weekly report failed\nError: {e}")


async def check_warmup_advancement() -> None:
    """Check if warmup phase can be advanced."""
    try:
        advanced = await advance_warmup_phase()
        if advanced:
            status = await get_warmup_status()
            await send_telegram_message(
                f"📈 Warmup phase advanced!\n"
                f"New phase: {status['phase']}\n"
                f"Daily cap: {status['daily_cap']}\n"
                f"Bounce rate (14d): {status['bounce_rate_14d']}%"
            )
    except Exception as e:
        print(f"warmup_check failed: {e}")


async def record_metrics_snapshot() -> None:
    """Record hourly metrics snapshot."""
    try:
        from oas.mcp_server import call_tool
        metrics = await call_tool("metrics_get", {"period_days": 1})
        
        import json
        data = json.loads(metrics.content[0].text) if metrics.content else {}
        
        async with get_db() as session:
            for metric_name, value in data.items():
                if isinstance(value, (int, float)):
                    await session.execute(text("""
                        INSERT INTO metrics_snapshots (metric_name, value, period_start, period_end)
                        VALUES (:name, :value, datetime('now', '-1 hour'), datetime('now'))
                    """), {"name": metric_name, "value": float(value)})
            await session.commit()
    except Exception as e:
        print(f"metrics_snapshot failed: {e}")


async def cleanup_old_drafts() -> None:
    """Archive drafts older than 30 days."""
    try:
        async with get_db() as session:
            result = await session.execute(text("""
                UPDATE drafts SET status = 'archived' 
                WHERE status IN ('pending', 'rejected') 
                AND created_at < datetime('now', '-30 days')
            """))
            await session.commit()
            count = result.rowcount
            if count > 0:
                print(f"Archived {count} old drafts")
    except Exception as e:
        print(f"cleanup_drafts failed: {e}")