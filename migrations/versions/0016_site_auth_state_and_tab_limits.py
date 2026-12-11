"""Add target_domains auth_state, auto_run_supported, blocked_reason, auth_checked_at with backfill.

Revision ID: 0016_site_auth_state_and_tab_limits
Revises: 0015_prune_browser_runtime_settings
Create Date: 2026-12-10 22:25:00
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

from oas.domain.urls import canonical_domain

revision: str = "0016_site_auth_state_and_tab_limits"
down_revision: str | Sequence[str] | None = "0015_prune_browser_runtime_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _parse_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val.replace(tzinfo=None)
    if isinstance(val, str) and val.strip():
        try:
            return datetime.fromisoformat(val.strip().replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def upgrade() -> None:
    op.add_column(
        "target_domains",
        sa.Column(
            "auth_state",
            sa.String(length=30),
            nullable=False,
            server_default="unclassified",
        ),
    )
    op.add_column(
        "target_domains",
        sa.Column(
            "auto_run_supported",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "target_domains",
        sa.Column("blocked_reason", sa.String(length=60), nullable=True),
    )
    op.add_column(
        "target_domains",
        sa.Column("auth_checked_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "idx_target_domains_auth_state",
        "target_domains",
        ["auth_state", "auto_run_supported"],
        unique=False,
    )

    conn = op.get_bind()
    now_naive = datetime.now(UTC).replace(tzinfo=None)

    suppressed_reasons: dict[str, str] = {}
    sup_rows = conn.execute(
        sa.text("SELECT value, reason FROM suppression_list WHERE entry_type = 'domain'")
    ).all()
    for val, reason in sup_rows:
        dom = canonical_domain(str(val or ""))
        if dom:
            suppressed_reasons[dom] = str(reason or "manual")

    active_logged_in_domains: set[str] = set()
    sess_rows = conn.execute(
        sa.text(
            "SELECT target_domain, logged_in_confirmed, expires_at FROM backlink_browser_sessions"
        )
    ).all()
    for raw_dom, logged_in, exp_raw in sess_rows:
        if not bool(logged_in):
            continue
        exp_dt = _parse_ts(exp_raw)
        if exp_dt is not None and exp_dt <= now_naive:
            continue
        dom = canonical_domain(str(raw_dom or ""))
        if dom:
            active_logged_in_domains.add(dom)

    dom_rows = conn.execute(
        sa.text("SELECT id, domain, status FROM target_domains")
    ).all()
    for dom_id, raw_dom, dom_status in dom_rows:
        dom = canonical_domain(str(raw_dom or ""))
        if str(dom_status or "") == "suppressed" or dom in suppressed_reasons:
            conn.execute(
                sa.text(
                    "UPDATE target_domains "
                    "SET auth_state = 'blocked', auto_run_supported = 0, "
                    "blocked_reason = COALESCE(blocked_reason, :reason), auth_checked_at = :now "
                    "WHERE id = :id"
                ),
                {
                    "id": int(dom_id),
                    "reason": suppressed_reasons.get(dom, "manual"),
                    "now": now_naive,
                },
            )
        elif dom in active_logged_in_domains:
            conn.execute(
                sa.text(
                    "UPDATE target_domains "
                    "SET auth_state = 'logged_in', auto_run_supported = 1, auth_checked_at = :now "
                    "WHERE id = :id"
                ),
                {"id": int(dom_id), "now": now_naive},
            )


def downgrade() -> None:
    with op.batch_alter_table("target_domains") as batch_op:
        batch_op.drop_index("idx_target_domains_auth_state")
        batch_op.drop_column("auth_checked_at")
        batch_op.drop_column("blocked_reason")
        batch_op.drop_column("auto_run_supported")
        batch_op.drop_column("auth_state")
