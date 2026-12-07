#!/usr/bin/env python3
"""
OAS Guardrails - Tier enforcement and warmup tracking
"""

from datetime import datetime, timedelta
from typing import Dict, Any, Optional

from oas.db import execute_raw, execute_scalar
from oas.config import settings


# Tier limits (can be overridden via dashboard config)
TIER_LIMITS = {
    "tier1": {
        "max_drafts_per_day": settings.TIER1_MAX_DRAFTS_PER_DAY,
        "max_pages_per_pr": settings.TIER1_MAX_PAGES_PER_PR,
        "warmup": {
            "week_1": {"daily_cap": settings.TIER1_WARMUP_WEEK1_CAP, "sender_domain": settings.sender_domains_list[0]},
            "week_2": {"daily_cap": settings.TIER1_WARMUP_WEEK2_CAP, "sender_domain": settings.sender_domains_list[0]},
            "week_3_plus": {
                "daily_cap": settings.TIER1_WARMUP_WEEK3_CAP,
                "sender_domain": settings.sender_domains_list[0],
                "requires": "bounce_rate < 3% for 14 consecutive days"
            },
        },
        "domain_dedup_days": settings.TIER1_DOMAIN_DEDUP_DAYS,
        "suppression_check": True,
        "mx_check": True,
        "require_approval_for_send": settings.TIER1_REQUIRE_APPROVAL_FOR_SEND,
        "forbidden": ["buy_links", "pbn", "scrape_spam", "expose_secrets", "ignore_optouts", "force_push_main"],
    },
    "tier2": {
        "max_drafts_per_day": settings.TIER2_MAX_DRAFTS_PER_DAY,
        "max_pages_per_pr": settings.TIER2_MAX_PAGES_PER_PR,
        "max_outreach_per_day": settings.TIER2_MAX_OUTREACH_PER_DAY,
        "require_approval_for_send": False,
        "require_approval_for_deploy": settings.TIER2_REQUIRE_APPROVAL_FOR_DEPLOY,
        "forbidden": ["buy_links", "pbn", "scrape_spam", "expose_secrets", "ignore_optouts", "force_push_main"],
    },
    "tier3": {
        "forbidden": ["buy_links", "pbn", "scrape_spam", "expose_secrets", "ignore_optouts", "force_push_main"],
    }
}


async def get_warmup_status() -> Dict[str, Any]:
    """Get current warmup phase and daily send cap."""
    # Determine warmup start date (first email sent)
    first_send = await execute_scalar("""
        SELECT MIN(date(sent_at)) FROM emails_sent WHERE sender_domain = :domain
    """, {"domain": settings.sender_domains_list[0]})
    
    if not first_send:
        return {
            "phase": "week_1",
            "day": 0,
            "daily_cap": TIER_LIMITS["tier1"]["warmup"]["week_1"]["daily_cap"],
            "sent_today": 0,
            "bounce_rate_14d": 0.0,
            "can_advance": False,
        }
    
    start_date = datetime.strptime(first_send, "%Y-%m-%d").date()
    today = datetime.utcnow().date()
    days_elapsed = (today - start_date).days
    
    # Determine phase
    if days_elapsed < 7:
        phase = "week_1"
        config = TIER_LIMITS["tier1"]["warmup"]["week_1"]
    elif days_elapsed < 14:
        phase = "week_2"
        config = TIER_LIMITS["tier1"]["warmup"]["week_2"]
    else:
        phase = "week_3_plus"
        config = TIER_LIMITS["tier1"]["warmup"]["week_3_plus"]
    
    # Count sent today
    sent_today = await execute_scalar("""
        SELECT COUNT(*) FROM emails_sent 
        WHERE sender_domain = :domain AND date(sent_at) = date('now')
    """, {"domain": settings.sender_domains_list[0]}) or 0
    
    # Calculate 14-day bounce rate
    bounce_rate = await execute_scalar("""
        SELECT 
            COUNT(CASE WHEN bounced = 1 THEN 1 END) * 1.0 / 
            NULLIF(COUNT(*), 0)
        FROM emails_sent
        WHERE sender_domain = :domain
        AND sent_at > datetime('now', '-14 days')
    """, {"domain": settings.sender_domains_list[0]}) or 0.0
    
    # Check if can advance to next phase
    can_advance = False
    if phase == "week_1" and days_elapsed >= 7:
        can_advance = True
    elif phase == "week_2" and days_elapsed >= 14 and bounce_rate < 0.03:
        can_advance = True
    
    return {
        "phase": phase,
        "day": days_elapsed,
        "daily_cap": config["daily_cap"],
        "sent_today": sent_today,
        "remaining_today": max(0, config["daily_cap"] - sent_today),
        "bounce_rate_14d": round(bounce_rate * 100, 2),
        "can_advance": can_advance,
        "next_phase_requirements": config.get("requires", "N/A"),
        "sender_domain": config["sender_domain"],
    }


async def advance_warmup_phase() -> bool:
    """Attempt to advance warmup phase if criteria met."""
    status = await get_warmup_status()
    if status["can_advance"]:
        # Phase advancement is automatic based on time/bounce rate
        # Just return success
        return True
    return False


def enforce_tier(action: str, tier: str = "tier1") -> None:
    """Enforce tier limits for an action."""
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["tier1"])
    
    # Check forbidden actions
    if action in limits.get("forbidden", []):
        raise PermissionError(f"Action '{action}' is forbidden in {tier}")
    
    # Check approval requirements
    if action in limits.get("require_approval", []):
        # In Phase 1, all sends require approval
        # This is checked at call site via actor parameter
        pass
    
    # Specific limit checks
    if action == "create_draft":
        # Check daily draft limit
        pass  # Checked in tool_draft_create
    
    elif action == "send_email":
        # Check warmup cap
        pass  # Checked in tool_outreach_send
    
    elif action == "deploy_pr":
        # Check page limit
        pass  # Checked in deploy_pr_create


async def check_daily_limits() -> Dict[str, Any]:
    """Check all daily limits for current tier."""
    warmup = await get_warmup_status()
    
    drafts_today = await execute_scalar("""
        SELECT COUNT(*) FROM drafts WHERE date(created_at) = date('now')
    """) or 0
    
    emails_sent_today = await execute_scalar("""
        SELECT COUNT(*) FROM emails_sent WHERE date(sent_at) = date('now')
    """) or 0
    
    return {
        "drafts": {
            "used": drafts_today,
            "limit": TIER_LIMITS["tier1"]["max_drafts_per_day"],
            "remaining": max(0, TIER_LIMITS["tier1"]["max_drafts_per_day"] - drafts_today),
        },
        "emails": {
            "used": emails_sent_today,
            "limit": warmup["daily_cap"],
            "remaining": max(0, warmup["daily_cap"] - emails_sent_today),
        },
        "warmup": warmup,
    }


async def check_domain_dedup(domain: str) -> Dict[str, Any]:
    """Check if domain has been contacted recently (90-day rule)."""
    count = await execute_scalar("""
        SELECT COUNT(*) FROM prospects
        WHERE domain = :domain
        AND created_at > datetime('now', '-90 days')
    """, {"domain": domain}) or 0
    
    limit = 3  # Max 3 contacts per domain per 90 days
    
    return {
        "domain": domain,
        "contacts_90d": count,
        "limit": limit,
        "allowed": count < limit,
        "remaining": max(0, limit - count),
    }


async def check_suppression(email_or_domain: str) -> bool:
    """Check if email or domain is suppressed."""
    row = await execute_raw(
        "SELECT 1 FROM suppression_list WHERE email_or_domain IN (:email, :domain)",
        {"email": email_or_domain, "domain": email_or_domain}
    )
    return len(row) > 0


async def check_mx_deliverability(domain: str) -> Dict[str, Any]:
    """Check MX record and SMTP deliverability for a domain."""
    from oas.utils.email import check_mx, verify_smtp
    
    mx_result = await check_mx(domain)
    if not mx_result["has_mx"]:
        return {"domain": domain, "deliverable": False, "reason": "No MX records", "mx": mx_result}
    
    # Try SMTP verification on first MX
    mx_host = mx_result["records"][0]["host"]
    smtp_result = await verify_smtp(mx_host, f"test@{domain}")
    
    return {
        "domain": domain,
        "deliverable": smtp_result["deliverable"],
        "reason": smtp_result.get("reason"),
        "mx": mx_result,
    }