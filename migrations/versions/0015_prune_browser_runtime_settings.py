"""Prune deprecated browser-use & per-funnel cap rows from system_config.

Revision ID: 0015_prune_browser_runtime_settings
Revises: 0014_domain_centric_and_vault
Create Date: 2026-12-10 05:10:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_prune_browser_runtime_settings"
down_revision: str | Sequence[str] | None = "0014_domain_centric_and_vault"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEPRECATED_KEYS = (
    "browser_use_mode",
    "browser_use_llm_provider",
    "browser_use_llm_model",
    "browser_use_unlimited",
    "browser_use_vision_enabled",
    "browser_use_non_captcha_max_retries",
    "browser_use_session_ttl_hours",
    "brand_profile_daily_limit",
    "directory_daily_limit",
    "contact_form_daily_limit",
    "github_pr_daily_limit",
    "listicle_daily_limit",
)


def upgrade() -> None:
    conn = op.get_bind()
    stmt = sa.text("DELETE FROM system_config WHERE key = :k")
    for key in _DEPRECATED_KEYS:
        conn.execute(stmt, {"k": key})


def downgrade() -> None:
    pass
