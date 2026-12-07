#!/usr/bin/env python3
"""
OAS Telegram Bot - Owner alerts and commands
"""

import asyncio
import logging
from typing import Optional

from telegram import Update, BotCommand
from telegram.ext import Application, CommandHandler, ContextTypes, filters, MessageHandler

from oas.config import settings
from oas.db import execute_raw, execute_scalar
from oas.mcp_server import call_tool
from oas.scheduler import get_scheduler_status
from oas.worker import get_worker_status
from oas.guardrails import get_warmup_status, check_daily_limits


# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Bot application
application: Optional[Application] = None


async def init_bot() -> Application:
    """Initialize Telegram bot application."""
    global application
    
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN not set, bot disabled")
        return None
    
    application = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
    
    # Register command handlers
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("drafts", cmd_drafts))
    application.add_handler(CommandHandler("approve", cmd_approve))
    application.add_handler(CommandHandler("reject", cmd_reject))
    application.add_handler(CommandHandler("reply", cmd_reply))
    application.add_handler(CommandHandler("jobs", cmd_jobs))
    application.add_handler(CommandHandler("warmup", cmd_warmup))
    application.add_handler(CommandHandler("report", cmd_report))
    application.add_handler(CommandHandler("pause", cmd_pause))
    application.add_handler(CommandHandler("resume", cmd_resume))
    application.add_handler(CommandHandler("config", cmd_config))
    application.add_handler(CommandHandler("help", cmd_help))
    
    # Set bot commands menu
    await application.bot.set_my_commands([
        BotCommand("start", "Show welcome message"),
        BotCommand("status", "Current metrics + queue status"),
        BotCommand("drafts", "List pending drafts"),
        BotCommand("approve", "Approve a draft: /approve <draft_id>"),
        BotCommand("reject", "Reject a draft: /reject <draft_id> <reason>"),
        BotCommand("reply", "Handle a reply: /reply <reply_id> <action>"),
        BotCommand("jobs", "Active background jobs"),
        BotCommand("warmup", "Warmup phase + daily caps"),
        BotCommand("report", "Generate weekly report now"),
        BotCommand("pause", "Pause all outbound sending"),
        BotCommand("resume", "Resume outbound sending"),
        BotCommand("config", "Show current guardrails"),
        BotCommand("help", "Show this help"),
    ])
    
    return application


async def start_bot() -> None:
    """Start the bot polling."""
    global application
    if application:
        await application.initialize()
        await application.start()
        await application.updater.start_polling()
        logger.info("Telegram bot started")


async def stop_bot() -> None:
    """Stop the bot."""
    global application
    if application:
        await application.updater.stop()
        await application.stop()
        await application.shutdown()
        logger.info("Telegram bot stopped")


def is_authorized(user_id: int) -> bool:
    """Check if user is authorized."""
    return user_id in settings.telegram_allowed_users_list


# ============================================================================
# COMMAND HANDLERS
# ============================================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        await update.message.reply_text("❌ Unauthorized")
        return
    
    await update.message.reply_text(
        "🤖 <b>OAS Bot — toolbox24.org Outreach Agent System</b>\n\n"
        "Use /help for commands or /status for quick overview.",
        parse_mode="HTML",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    help_text = (
        "<b>OAS Bot Commands</b>\n\n"
        "<b>Overview</b>\n"
        "• /status — Metrics + queue + warmup\n"
        "• /config — Current guardrails\n\n"
        "<b>Drafts</b>\n"
        "• /drafts — List pending drafts\n"
        "• /approve &lt;id&gt; — Approve draft\n"
        "• /reject &lt;id&gt; &lt;reason&gt; — Reject draft\n\n"
        "<b>Replies</b>\n"
        "• /reply &lt;id&gt; &lt;action&gt; — Handle reply\n"
        "  Actions: suppress, win, updater, human\n\n"
        "<b>Jobs & Reports</b>\n"
        "• /jobs — Active background jobs\n"
        "• /warmup — Warmup phase details\n"
        "• /report — Generate weekly report now\n\n"
        "<b>Control</b>\n"
        "• /pause — Pause all outbound\n"
        "• /resume — Resume outbound"
    )
    await update.message.reply_text(help_text, parse_mode="HTML")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    # Get metrics
    metrics_result = await call_tool("metrics_get", {"period_days": 7})
    import json
    metrics = json.loads(metrics_result.content[0].text) if metrics_result.content else {}
    
    # Get queue status
    scheduler_status = get_scheduler_status()
    worker_status = get_worker_status()
    
    # Pending actions
    pending_drafts = await execute_scalar("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") or 0
    unhandled_replies = await execute_scalar("SELECT COUNT(*) FROM replies WHERE handled = 0") or 0
    
    # Warmup
    warmup = await get_warmup_status()
    
    text = (
        f"📊 <b>OAS Status — toolbox24.org</b>\n\n"
        f"<b>Metrics (7d)</b>\n"
        f"📧 Drafts: {metrics.get('drafts_created', 0)}\n"
        f"📤 Sent: {metrics.get('emails_sent', 0)}\n"
        f"💬 Replied: {metrics.get('replies_received', 0)}\n"
        f"🔗 Won: {metrics.get('links_won', 0)}\n"
        f"📉 Bounce: {metrics.get('bounce_rate', 0):.1%}\n"
        f"🚫 Opt-outs: {metrics.get('opt_outs', 0)}\n\n"
        f"<b>Queue</b>\n"
        f"📋 Pending drafts: {pending_drafts}\n"
        f"📬 Unhandled replies: {unhandled_replies}\n"
        f"⚙️ Scheduler: {'🟢' if scheduler_status['running'] else '🔴'} ({len(scheduler_status['jobs'])} jobs)\n"
        f"👷 Workers: {worker_status['running']}/{worker_status['count']}\n\n"
        f"<b>Warmup</b>\n"
        f"Phase: {warmup['phase']} (day {warmup['day']})\n"
        f"Daily cap: {warmup['daily_cap']} | Sent today: {warmup['sent_today']}\n"
        f"Bounce (14d): {warmup['bounce_rate_14d']}%"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_drafts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    drafts_result = await call_tool("draft_list", {"status": "pending", "limit": 10})
    import json
    drafts = json.loads(drafts_result.content[0].text) if drafts_result.content else []
    
    if not drafts:
        await update.message.reply_text("📭 No pending drafts")
        return
    
    lines = ["📋 <b>Pending Drafts</b>\n"]
    for d in drafts[:10]:
        lines.append(
            f"#{d['id']} | Step {d['step_number']} | {d['recipient_email']}\n"
            f"  Subject: {d['subject'][:60]}..."
        )
    
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    args = context.args
    if not args:
        await update.message.reply_text("Usage: /approve <draft_id>")
        return
    
    try:
        draft_id = int(args[0])
    except ValueError:
        await update.message.reply_text("Invalid draft ID")
        return
    
    result = await call_tool("draft_approve", {"draft_id": draft_id, "actor": "owner"})
    import json
    data = json.loads(result.content[0].text) if result.content else {}
    
    if data.get("status") == "approved":
        await update.message.reply_text(f"✅ Draft #{draft_id} approved")
    else:
        await update.message.reply_text(f"❌ Failed: {data}")


async def cmd_reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Usage: /reject <draft_id> <reason>")
        return
    
    try:
        draft_id = int(args[0])
        reason = " ".join(args[1:])
    except ValueError:
        await update.message.reply_text("Invalid draft ID")
        return
    
    result = await call_tool("draft_reject", {"draft_id": draft_id, "reason": reason})
    import json
    data = json.loads(result.content[0].text) if result.content else {}
    
    if data.get("status") == "rejected":
        await update.message.reply_text(f"❌ Draft #{draft_id} rejected: {reason}")
    else:
        await update.message.reply_text(f"❌ Failed: {data}")


async def cmd_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Usage: /reply <reply_id> <action>\nActions: suppress, win, updater, human")
        return
    
    try:
        reply_id = int(args[0])
        action_map = {
            "suppress": "suppress",
            "win": "log_win",
            "updater": "invoke_updater",
            "human": "draft_human_reply",
        }
        action = action_map.get(args[1].lower())
        if not action:
            await update.message.reply_text("Invalid action. Use: suppress, win, updater, human")
            return
    except ValueError:
        await update.message.reply_text("Invalid reply ID")
        return
    
    result = await call_tool("reply_handle", {"reply_id": reply_id, "action": action})
    import json
    data = json.loads(result.content[0].text) if result.content else {}
    
    await update.message.reply_text(f"✅ Reply #{reply_id} handled: {data.get('status', action)}")


async def cmd_jobs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    result = await call_tool("job_status", {"status": "all", "limit": 10})
    import json
    jobs = json.loads(result.content[0].text) if result.content else []
    
    if not jobs:
        await update.message.reply_text("📭 No jobs in queue")
        return
    
    lines = ["⚙️ <b>Job Queue</b>\n"]
    for j in jobs:
        status_emoji = {"pending": "⏳", "running": "🔄", "completed": "✅", "failed": "❌"}.get(j["status"], "❓")
        lines.append(f"{status_emoji} #{j['id']} | {j['job_type']} | {j['status']}")
    
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_warmup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    warmup = await get_warmup_status()
    limits = await check_daily_limits()
    
    text = (
        f"📈 <b>Warmup Status</b>\n\n"
        f"Phase: <b>{warmup['phase']}</b> (day {warmup['day']})\n"
        f"Daily cap: <b>{warmup['daily_cap']}</b>\n"
        f"Sent today: {warmup['sent_today']} / {warmup['daily_cap']} ({warmup['remaining_today']} remaining)\n"
        f"Bounce rate (14d): <b>{warmup['bounce_rate_14d']}%</b>\n"
        f"Sender domain: {warmup['sender_domain']}\n\n"
        f"Drafts today: {limits['drafts']['used']}/{limits['drafts']['limit']}\n"
        f"Emails today: {limits['emails']['used']}/{limits['emails']['limit']}\n\n"
        f"Next phase: {warmup['next_phase_requirements']}"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    await update.message.reply_text("📊 Generating weekly report...")
    
    from datetime import date, timedelta
    week_start = (date.today() - timedelta(days=date.today().weekday())).isoformat()
    
    result = await call_tool("weekly_report_generate", {"week_start": week_start, "include_alerts": True})
    report_text = result.content[0].text if result.content else "Report generated"
    
    # Split long messages
    if len(report_text) > 4000:
        for i in range(0, len(report_text), 4000):
            await update.message.reply_text(report_text[i:i+4000], parse_mode="HTML")
    else:
        await update.message.reply_text(report_text, parse_mode="HTML")


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    # TODO: Implement pause flag in DB
    await update.message.reply_text("⏸️ Outbound paused (not fully implemented)")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    # TODO: Implement resume flag in DB
    await update.message.reply_text("▶️ Outbound resumed (not fully implemented)")


async def cmd_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    
    import json
    text = f"⚙️ <b>Guardrails Config</b>\n\n<pre>{json.dumps(TIER_LIMITS, indent=2)[:3500]}</pre>"
    await update.message.reply_text(text, parse_mode="HTML")


# Import here to avoid circular
from oas.guardrails import TIER_LIMITS


# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

async def send_telegram_message(text: str, parse_mode: str = "HTML") -> bool:
    """Send a message to the configured Telegram chat."""
    global application
    
    if not application or not settings.TELEGRAM_BOT_TOKEN:
        return False
    
    try:
        await application.bot.send_message(
            chat_id=settings.TELEGRAM_CHAT_ID,
            text=text,
            parse_mode=parse_mode,
            disable_web_page_preview=True,
        )
        return True
    except Exception as e:
        logger.error(f"Failed to send Telegram message: {e}")
        return False


async def send_alert(alert_type: str, details: str, action: str = "", link: str = "") -> bool:
    """Send formatted alert message."""
    text = (
        f"🚨 <b>ALERT — toolbox24.org</b>\n"
        f"Type: {alert_type}\n"
        f"Details: {details}\n"
    )
    if action:
        text += f"Action: {action}\n"
    if link:
        text += f"Link: {link}\n"
    
    return await send_telegram_message(text)