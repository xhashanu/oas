"""Telegram daemon entrypoint."""

from __future__ import annotations

from oas.config import get_settings
from oas.container import build_container
from oas.observability import configure_logging
from oas.transport.telegram.bot import OASTelegramBot


def main() -> None:
    """Start long-polling Telegram bot daemon."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env == "prod")
    container = build_container(settings)
    bot = OASTelegramBot(container)
    app = bot.build_application()
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
