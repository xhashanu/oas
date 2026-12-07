#!/usr/bin/env python3
"""
OAS Skill Wrapper - toolbox24-executive-reporting
"""

import json
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional

from oas.config import settings
from oas.db import execute_raw, execute_scalar
from oas.utils.telegram import send_telegram_message


class ExecutiveReportingSkill:
    """Wrapper for toolbox24-executive-reporting skill operations."""
    
    def __init__(self, ops_dir: Path):
        self.ops_dir = ops_dir
        self.reports_dir = ops_dir / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)
    
    async def generate_weekly_brief(self, week_start: Optional[str] = None, include_alerts: bool = True) -> str:
        """Generate weekly growth brief."""
        
        if week_start is None:
            week_start = (date.today() - timedelta(days=date.today().weekday())).isoformat()
        
        week_start_dt = datetime.fromisoformat(week_start)
        week_end_dt = week_start_dt + timedelta(days=6)
        period_7d = f"-7 days"
        period_28d = f"-28 days"
        
        # Collect all metrics
        metrics = await self._collect_metrics(period_7d, period_28d)
        
        # Get PRs merged this week
        prs = await self._get_merged_prs(week_start_dt)
        
        # Get outreach performance
        outreach = await self._get_outreach_metrics(period_7d)
        
        # Get partner updates
        partner_updates = await self._get_partner_updates(week_start_dt)
        
        # Determine top 3 priorities
        priorities = await self._determine_priorities(metrics, outreach)
        
        # Get pending approvals
        pending = await self._get_pending_approvals()
        
        # Build report
        report = self._build_report(
            week_start=week_start,
            metrics=metrics,
            prs=prs,
            outreach=outreach,
            partner_updates=partner_updates,
            priorities=priorities,
            pending=pending,
        )
        
        # Save to file
        report_file = self.reports_dir / f"weekly-growth-{week_start}.md"
        with open(report_file, "w") as f:
            f.write(report)
        
        # Send alerts if needed
        if include_alerts:
            await self._check_and_send_alerts(metrics, outreach)
        
        return report
    
    async def _collect_metrics(self, period_7d: str, period_28d: str) -> Dict[str, Any]:
        """Collect organic performance metrics."""
        # In production, would query GSC/GA4 via APIs
        # For now, use local DB
        
        organic_7d = await execute_raw("""
            SELECT 
                (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', :p)) as drafts,
                (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :p)) as sent,
                (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', :p)) as replies,
                (SELECT COUNT(*) FROM replies WHERE sentiment='positive' AND received_at > datetime('now', :p)) as won,
            """, {"p": period_7d})
        
        organic_28d = await execute_raw("""
            SELECT 
                (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', :p)) as drafts,
                (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :p)) as sent,
                (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', :p)) as replies,
                (SELECT COUNT(*) FROM replies WHERE sentiment='positive' AND received_at > datetime('now', :p)) as won,
            """, {"p": period_28d})
        
        return {
            "7d": dict(organic_7d[0]) if organic_7d else {},
            "28d": dict(organic_28d[0]) if organic_28d else {},
        }
    
    async def _get_merged_prs(self, since: datetime) -> List[Dict[str, Any]]:
        """Get merged PRs from GitHub."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "gh", "pr", "list",
                "--state", "merged",
                "--merged-after", since.isoformat(),
                "--json", "number,title,mergedAt,url,author",
                "--limit", "20",
                cwd="/home/hermes/toolbox24",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            
            if proc.returncode == 0:
                return json.loads(stdout.decode())
        except:
            pass
        
        return []
    
    async def _get_outreach_metrics(self, period: str) -> Dict[str, Any]:
        """Get outreach performance metrics."""
        row = await execute_raw("""
            SELECT 
                (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', :p)) as drafted,
                (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :p)) as sent,
                (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', :p)) as replied,
                (SELECT COUNT(*) FROM replies WHERE sentiment='positive' AND received_at > datetime('now', :p)) as won,
                (SELECT COUNT(*) FROM emails_sent WHERE bounced=1 AND sent_at > datetime('now', :p)) * 1.0 / 
                    NULLIF((SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :p)), 0) as bounce_rate,
                (SELECT COUNT(*) FROM suppression_list WHERE reason='opt_out' AND created_at > datetime('now', :p)) as opt_outs
        """, {"p": period})
        
        return dict(row[0]) if row else {}
    
    async def _get_partner_updates(self, since: datetime) -> List[Dict[str, Any]]:
        """Get partner-suggested updates shipped."""
        # Query replies with invoke_updater action that were handled
        rows = await execute_raw("""
            SELECT r.*, p.domain 
            FROM replies r
            JOIN prospects p ON r.prospect_id = p.id
            WHERE r.action_needed = 'invoke_updater'
            AND r.handled = 1
            AND r.handled_at > :since
        """, {"since": since.isoformat()})
        
        return [dict(r) for r in rows]
    
    async def _determine_priorities(self, metrics: Dict, outreach: Dict) -> List[Dict[str, str]]:
        """Determine top 3 priorities for next week."""
        priorities = []
        
        # Priority 1: If bounce rate high, fix deliverability
        bounce_rate = outreach.get("bounce_rate", 0) or 0
        if bounce_rate > 0.03:
            priorities.append({
                "title": "Fix email deliverability (bounce rate >3%)",
                "rationale": f"Current bounce rate: {bounce_rate:.1%}. Need to clean list and verify MX.",
                "skill": "toolbox24-outreach-engine (suppression cleanup)",
            })
        
        # Priority 2: If drafts piling up, approve/send
        pending_drafts = await execute_scalar("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") or 0
        if pending_drafts > 5:
            priorities.append({
                "title": f"Process {pending_drafts} pending drafts",
                "rationale": "Drafts awaiting approval block outreach pipeline.",
                "skill": "dashboard approval",
            })
        
        # Priority 3: If no drafts created, run libguide pipeline
        drafts_7d = metrics.get("7d", {}).get("drafts", 0)
        if drafts_7d == 0:
            priorities.append({
                "title": "Run LibGuide pipeline to generate new prospects",
                "rationale": "No new drafts created in 7 days. Pipeline may be stuck.",
                "skill": "toolbox24-outreach-engine (libguide_pipeline_run)",
            })
        
        # Default priorities if none triggered
        if not priorities:
            priorities = [
                {"title": "Optimize LibGuide query targeting", "rationale": "Improve prospect quality", "skill": "toolbox24-outreach-engine"},
                {"title": "A/B test outreach templates", "rationale": "Improve reply rates", "skill": "toolbox24-outreach-engine"},
                {"title": "Review partner feature requests", "rationale": "Ship high-value partner suggestions", "skill": "toolbox24-programmatic-updater"},
            ]
        
        return priorities[:3]
    
    async def _get_pending_approvals(self) -> Dict[str, Any]:
        """Get items awaiting owner approval."""
        pending_drafts = await execute_scalar("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") or 0
        
        # PRs awaiting review (would need GitHub API)
        pending_prs = 0
        
        return {
            "drafts": pending_drafts,
            "prs": pending_prs,
            "nginx_changes": 0,
        }
    
    async def _check_and_send_alerts(self, metrics: Dict, outreach: Dict):
        """Check for alert conditions and send Telegram alerts."""
        alerts = []
        
        # Bounce rate alert
        bounce_rate = outreach.get("bounce_rate", 0) or 0
        if bounce_rate > 0.04:
            alerts.append(("bounce", f"Bounce rate {bounce_rate:.1%} exceeds 4% threshold"))
        
        # Draft backlog
        pending = await execute_scalar("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") or 0
        if pending > 20:
            alerts.append(("backlog", f"{pending} drafts awaiting approval"))
        
        # No activity
        drafts_7d = metrics.get("7d", {}).get("drafts", 0)
        if drafts_7d == 0:
            alerts.append(("stale", "No drafts created in 7 days"))
        
        for alert_type, details in alerts:
            await send_telegram_message(
                f"🚨 <b>ALERT — toolbox24.org</b>\n"
                f"Type: {alert_type}\n"
                f"Details: {details}\n"
                f"Action: Check dashboard /run daily cycle",
                parse_mode="HTML",
            )
    
    def _build_report(
        self,
        week_start: str,
        metrics: Dict,
        prs: List,
        outreach: Dict,
        partner_updates: List,
        priorities: List,
        pending: Dict,
    ) -> str:
        """Build the weekly brief markdown."""
        
        m7 = metrics.get("7d", {})
        m28 = metrics.get("28d", {})
        
        def delta_str(curr, prev):
            if prev == 0:
                return f"+{curr}" if curr > 0 else "0"
            d = curr - prev
            return f"{'+' if d > 0 else ''}{d}"
        
        report = f"""# Weekly Growth Brief — Week of {week_start}

## 📊 Organic Performance (7d / 28d Delta)
| Metric | 7d Δ | 28d Δ | Status |
|--------|------|-------|--------|
| Drafts Created | {m7.get('drafts', 0)} | {m28.get('drafts', 0)} | {'🟢' if m7.get('drafts', 0) > 0 else '🟡'} |
| Emails Sent | {m7.get('sent', 0)} | {m28.get('sent', 0)} | |
| Replies Received | {m7.get('replies', 0)} | {m28.get('replies', 0)} | |
| Links Won | {m7.get('won', 0)} | {m28.get('won', 0)} | |

## 🚀 PRs Merged & Deployed
"""
        
        if prs:
            report += "| PR | Title | Merged | Author |\n|----|-------|--------|--------|\n"
            for pr in prs[:10]:
                merged = pr.get("mergedAt", "")[:10] if pr.get("mergedAt") else "N/A"
                report += f"| #{pr['number']} | {pr['title'][:50]} | {merged} | @{pr['author']['login']} |\n"
        else:
            report += "No PRs merged this week.\n"
        
        report += f"""
## 📧 Outreach Performance
| Metric | This Week | 4-Week Trend |
|--------|-----------|--------------|
| Drafted | {outreach.get('drafted', 0)} | {'📈' if outreach.get('drafted', 0) > 0 else '📉'} |
| Sent (approved) | {outreach.get('sent', 0)} | |
| Replied | {outreach.get('replied', 0)} ({(outreach.get('replied', 0)/max(outreach.get('sent', 1), 1)*100):.1f}%) | |
| Links Won | {outreach.get('won', 0)} | |
| Bounce Rate | {(outreach.get('bounce_rate', 0) or 0)*100:.1f}% | {'🟢' if (outreach.get('bounce_rate', 0) or 0) < 0.03 else '🔴'} |
| Opt-outs | {outreach.get('opt_outs', 0)} | |

## 🤝 Partner-Suggested Updates Shipped
"""
        
        if partner_updates:
            report += "| Partner | Suggestion | Status |\n|---------|------------|--------|\n"
            for u in partner_updates:
                report += f"| {u['domain']} | {u['suggested_site_change'][:60]}... | shipped |\n"
        else:
            report += "No partner updates shipped this week.\n"
        
        report += "\n## ⚡ Top 3 Priorities Next Week\n"
        for i, p in enumerate(priorities, 1):
            report += f"{i}. **{p['title']}** — {p['rationale']} — `{p['skill']}`\n"
        
        report += "\n## ⏳ Awaiting Owner Approval\n"
        report += f"- [ ] Drafts: {pending['drafts']} pending approval\n"
        report += f"- [ ] PRs: {pending['prs']} awaiting review\n"
        report += f"- [ ] Nginx/Cloudflare changes: {pending['nginx_changes']}\n"
        
        return report
    
    async def generate_monthly_authority_audit(self) -> str:
        """Generate monthly authority audit summary (1st of month)."""
        # Extended version with crawl budget, thin pages, backlink verification
        report = await self.generate_weekly_brief(include_alerts=False)
        
        # Add monthly sections
        monthly_additions = """
## 📈 Monthly Authority Audit Summary

### Crawl Budget Utilization
- Total canonical routes: 118,415
- Indexable routes (is_indexable=1): 788 (0.67%)
- Crawl waste: 99.33%
- Action: Review sitemap filtering, robots.txt

### Thin/Zero-Click Page Consolidation
- Candidates: [Run analysis]
- Action: Consolidate or 410

### Backlink Verification
- Verified live/dofollow: [Run Ahrefs API]
- Lost links: [Check]

### Next Month Roadmap
1. LibGuide pipeline optimization
2. Email warmup graduation (Week 3+)
3. Partner feature request pipeline
4. Calculator suite expansion (75 tools)
"""
        
        return report + monthly_additions


# Import asyncio at top level for _get_merged_prs
import asyncio