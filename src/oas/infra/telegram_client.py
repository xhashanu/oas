"""Stateless Telegram Bot API HTTP dispatcher with HTML escaping and retries."""

from __future__ import annotations

import html
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from oas.config import Settings
from oas.observability import get_logger

logger = get_logger(__name__)


class TelegramHttpClient:
    """Cross-process stateless Telegram notification sender."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self._token = (
            settings.telegram_bot_token.get_secret_value()
            if settings.telegram_bot_token
            else None
        )
        self._chat_ids = list(settings.telegram_admin_chat_ids)
        self._http = http_client

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat_ids)

    async def send_alert(
        self,
        *,
        title: str,
        details: str,
        severity: str = "info",
        inline_buttons: list[list[dict[str, str]]] | None = None,
    ) -> bool:
        """Send an HTML-escaped notification to configured admin chats."""
        if not self.enabled or self._token is None:
            return False

        icon = {"critical": "🚨", "warning": "⚠️", "info": "ℹ️"}.get(severity, "📢")
        safe_title = html.escape(title, quote=True)
        safe_details = html.escape(details, quote=True)
        text = f"{icon} <b>{safe_title}</b>\n{safe_details}"[:4000]

        payload_base: dict[str, Any] = {
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if inline_buttons:
            payload_base["reply_markup"] = {"inline_keyboard": inline_buttons}

        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        client = self._http or httpx.AsyncClient(timeout=10.0)
        close_after = self._http is None
        sent_any = False
        try:
            for chat_id in self._chat_ids:
                payload = {**payload_base, "chat_id": chat_id}
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(3),
                    wait=wait_exponential(multiplier=1, min=1, max=8),
                    retry=retry_if_exception_type(httpx.HTTPError),
                    reraise=True,
                ):
                    with attempt:
                        resp = await client.post(url, json=payload)
                        resp.raise_for_status()
                sent_any = True
        except Exception as exc:
            logger.error("telegram_send_failed", error=str(exc))
            return False
        finally:
            if close_after:
                await client.aclose()
        return sent_any
