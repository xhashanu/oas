"""Interactive owner Telegram bot with admin allowlist and inline draft approvals."""

from __future__ import annotations

import html
import json
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from oas.container import ServiceContainer
from oas.domain.enums import ReplyAction
from oas.domain.errors import OASError
from oas.observability import get_logger

logger = get_logger(__name__)


class OASTelegramBot:
    """Handles owner Telegram commands and inline Approve/Reject callbacks."""

    def __init__(self, container: ServiceContainer) -> None:
        self._c = container
        self._allowed_chats = set(container.settings.telegram_admin_chat_ids)

    def _is_authorized(self, update: Update) -> bool:
        chat = update.effective_chat
        user = update.effective_user
        candidates = {c for c in (chat.id if chat else None, user.id if user else None) if c is not None}
        return bool(candidates & self._allowed_chats)

    def build_application(self) -> Application[Any, Any, Any, Any, Any, Any]:
        token = (
            self._c.settings.telegram_bot_token.get_secret_value()
            if self._c.settings.telegram_bot_token
            else None
        )
        if not token:
            raise RuntimeError("OAS_TELEGRAM_BOT_TOKEN is not configured")

        app = Application.builder().token(token).build()
        app.add_handler(CommandHandler("start", self.cmd_help))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("status", self.cmd_status))
        app.add_handler(CommandHandler("pause", self.cmd_pause))
        app.add_handler(CommandHandler("resume", self.cmd_resume))
        app.add_handler(CommandHandler("drafts", self.cmd_drafts))
        app.add_handler(CommandHandler("approve", self.cmd_approve))
        app.add_handler(CommandHandler("reject", self.cmd_reject))
        app.add_handler(CommandHandler("reply", self.cmd_reply))
        app.add_handler(CommandHandler("jobs", self.cmd_jobs))
        app.add_handler(CommandHandler("report", self.cmd_report))
        app.add_handler(CommandHandler("config", self.cmd_config))
        app.add_handler(CallbackQueryHandler(self.on_callback))
        return app

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        await update.message.reply_text(
            "<b>OAS v2.0 Owner Controls</b>\n"
            "/status — Live DB, workers &amp; 24h workspace caps\n"
            "/drafts — List pending drafts with inline Approve/Reject\n"
            "/approve &lt;id&gt; — Approve draft\n"
            "/reject &lt;id&gt; &lt;reason&gt; — Reject draft\n"
            "/reply &lt;id&gt; &lt;suppress|log_win|invoke_updater|draft_human_reply|ignore&gt;\n"
            "/jobs — Recent background jobs\n"
            "/report — Weekly funnel &amp; catalog brief\n"
            "/pause [reason] — Pause all outbound sending\n"
            "/resume — Resume outbound sending\n"
            "/config — Dynamic guardrail settings",
            parse_mode="HTML",
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        _, data = await self._c.health.readiness()
        ws_lines = [
            f"• {html.escape(w['label'])} ({w['role']}): {w['sent_last_24h']}/{w['daily_cap']} [{w['status']}]"
            for w in data["metrics"]["workspaces"]
        ]
        ws_block = "\n".join(ws_lines) if ws_lines else "None connected"
        await update.message.reply_text(
            f"<b>OAS Readiness:</b> {html.escape(data['status'])}\n"
            f"<b>Paused:</b> {data['controls']['outbound_paused']}\n"
            f"<b>Active Workers:</b> {data['components']['active_workers']}\n"
            f"<b>Pending Drafts:</b> {data['metrics']['pending_drafts']}\n"
            f"<b>Unhandled Replies:</b> {data['metrics']['unhandled_replies']}\n\n"
            f"<b>Workspaces (24h):</b>\n{ws_block}",
            parse_mode="HTML",
        )

    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        reason = " ".join(context.args or []) or "Paused via Telegram"
        actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
        await self._c.config.pause_outbound(
            reason=reason, actor_id=actor, actor_scope="admin:*", correlation_id="tg-pause"
        )
        await update.message.reply_text(f"⏸️ Outbound paused: {html.escape(reason)}", parse_mode="HTML")

    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
        await self._c.config.resume_outbound(
            actor_id=actor, actor_scope="admin:*", correlation_id="tg-resume"
        )
        await update.message.reply_text("▶️ Outbound sending resumed.")

    async def cmd_drafts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        drafts, total = await self._c.drafts.list_drafts(status="pending", limit=5)
        if not drafts:
            await update.message.reply_text("📭 No pending drafts.")
            return
        for d in drafts:
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ Approve", callback_data=f"approve:{d['id']}"),
                        InlineKeyboardButton("❌ Reject", callback_data=f"reject:{d['id']}"),
                    ]
                ]
            )
            warnings = d.get("quality_warnings") or []
            warn_line = ""
            if warnings:
                errs = sum(1 for w in warnings if isinstance(w, dict) and w.get("severity") == "error")
                codes = ", ".join(str(w.get("code") or "") for w in warnings[:3] if isinstance(w, dict))
                prefix = f"🛑 {errs} error(s), " if errs else "⚠️ "
                warn_line = f"\n{prefix}{len(warnings)} check(s): {html.escape(codes)}"
            msg = (
                f"<b>Draft #{d['id']}</b> (v{d['version']}, step {d['step_number']})\n"
                f"To: {html.escape(str(d.get('contact_email') or ''))}\n"
                f"Subject: {html.escape(str(d['subject']))}"
                f"{warn_line}\n\n"
                f"<pre>{html.escape(str(d['body_text'])[:600])}</pre>"
            )
            await update.message.reply_text(msg, parse_mode="HTML", reply_markup=kb)
        if total > len(drafts):
            await update.message.reply_text(f"Showing 5 of {total} pending drafts.")

    async def cmd_approve(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        if not context.args:
            await update.message.reply_text("Usage: /approve <draft_id>")
            return
        try:
            draft_id = int(context.args[0])
            actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
            await self._c.drafts.approve_draft(
                draft_id,
                actor_id=actor,
                actor_scopes={"outreach:approve", "admin:*"},
                correlation_id=f"tg-approve-{draft_id}",
            )
            await update.message.reply_text(f"✅ Draft #{draft_id} approved.")
        except (ValueError, OASError) as exc:
            await update.message.reply_text(f"❌ {html.escape(str(exc))}", parse_mode="HTML")

    async def cmd_reject(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        if not context.args or len(context.args) < 2:
            await update.message.reply_text("Usage: /reject <draft_id> <reason>")
            return
        try:
            draft_id = int(context.args[0])
            reason = " ".join(context.args[1:])
            actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
            await self._c.drafts.reject_draft(
                draft_id,
                reason=reason,
                actor_id=actor,
                actor_scope="outreach:approve",
                correlation_id=f"tg-reject-{draft_id}",
            )
            await update.message.reply_text(f"❌ Draft #{draft_id} rejected.")
        except (ValueError, OASError) as exc:
            await update.message.reply_text(f"❌ {html.escape(str(exc))}", parse_mode="HTML")

    async def cmd_reply(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        if not context.args or len(context.args) < 2:
            await update.message.reply_text(
                "Usage: /reply <reply_id> <suppress|log_win|invoke_updater|draft_human_reply|ignore>"
            )
            return
        try:
            reply_id = int(context.args[0])
            action = ReplyAction(context.args[1].lower())
            actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
            await self._c.inbox.handle_reply(
                reply_id,
                action=action,
                actor_id=actor,
                actor_scope="dashboard:write",
                correlation_id=f"tg-reply-{reply_id}",
            )
            await update.message.reply_text(f"✅ Reply #{reply_id} handled ({action.value}).")
        except (ValueError, OASError) as exc:
            await update.message.reply_text(f"❌ {html.escape(str(exc))}", parse_mode="HTML")

    async def cmd_jobs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        jobs, _ = await self._c.jobs.list_jobs(limit=10)
        if not jobs:
            await update.message.reply_text("📭 Job queue is empty.")
            return
        lines = [f"#{j['id']} | {html.escape(j['job_type'])} | {j['status']}" for j in jobs]
        await update.message.reply_text("\n".join(lines))

    async def cmd_report(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        brief = await self._c.reporting.generate_weekly_brief()
        await update.message.reply_text(brief["markdown"][:4000])

    async def cmd_config(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.message:
            return
        cfg = await self._c.config.get_runtime_config()
        await update.message.reply_text(
            f"<pre>{html.escape(json.dumps(cfg.model_dump(mode='json'), indent=2))}</pre>",
            parse_mode="HTML",
        )

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update) or not update.callback_query:
            return
        query = update.callback_query
        await query.answer()
        data = str(query.data or "")
        if ":" not in data:
            return
        op, raw_id = data.split(":", 1)
        try:
            target_id = int(raw_id)
            actor = f"telegram:{update.effective_user.id if update.effective_user else 'owner'}"
            if op == "approve":
                await self._c.drafts.approve_draft(
                    target_id,
                    actor_id=actor,
                    actor_scopes={"outreach:approve", "admin:*"},
                    correlation_id=f"tg-cb-approve-{target_id}",
                )
                await query.edit_message_text(
                    f"✅ Draft #{target_id} approved by {html.escape(actor)}",
                    reply_markup=None,
                )
            elif op == "reject":
                await self._c.drafts.reject_draft(
                    target_id,
                    reason="Rejected via Telegram inline button",
                    actor_id=actor,
                    actor_scope="outreach:approve",
                    correlation_id=f"tg-cb-reject-{target_id}",
                )
                await query.edit_message_text(
                    f"❌ Draft #{target_id} rejected by {html.escape(actor)}",
                    reply_markup=None,
                )
            elif op == "approve_pr":
                res = await self._c.updater.approve_pending_patch_job(
                    target_id,
                    actor_id=actor,
                    actor_scopes={"dashboard:write", "admin:*"},
                    correlation_id=f"tg-cb-approve-pr-{target_id}",
                )
                pr_url = html.escape(str(res.get("pr_url") or res.get("branch") or ""))
                await query.edit_message_text(
                    f"✅ PR approved &amp; pushed for Job #{target_id} by {html.escape(actor)}\n{pr_url}",
                    parse_mode="HTML",
                    reply_markup=None,
                )
            elif op == "reject_pr":
                await self._c.updater.reject_pending_patch_job(
                    target_id,
                    reason="Rejected via Telegram inline button",
                    actor_id=actor,
                    actor_scopes={"dashboard:write", "admin:*"},
                    correlation_id=f"tg-cb-reject-pr-{target_id}",
                )
                await query.edit_message_text(
                    f"❌ PR rejected for Job #{target_id} by {html.escape(actor)}",
                    reply_markup=None,
                )
        except (ValueError, OASError) as exc:
            await query.edit_message_text(
                f"⚠️ Action failed: {html.escape(str(exc))}",
                reply_markup=None,
            )
