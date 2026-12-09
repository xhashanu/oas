"""Add target_domains, portal_credentials vault, and target_domain_id foreign keys with backfill.

Revision ID: 0014_domain_centric_and_vault
Revises: 0013_shared_browser_lease
Create Date: 2026-12-10 03:20:00
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

from oas.domain.urls import canonical_domain

revision: str = "0014_domain_centric_and_vault"
down_revision: str | Sequence[str] | None = "0013_shared_browser_lease"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _infer_site_type(domain: str, funnels: set[str]) -> str:
    low = domain.lower()
    if low == "github.com" or low.endswith(".github.io"):
        return "github"
    if low.endswith(".edu") or ".edu." in low or ".ac." in low:
        return "edu"
    if funnels & {"directory_launchpad", "brand_profile"}:
        return "directory"
    return "website"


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
    op.create_table(
        "target_domains",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column(
            "site_type",
            sa.String(length=30),
            server_default="website",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default="discovered",
            nullable=False,
        ),
        sa.Column(
            "priority_score",
            sa.Integer(),
            server_default="50",
            nullable=False,
        ),
        sa.Column("tags_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("reminder_at", sa.DateTime(), nullable=True),
        sa.Column(
            "links_live_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "dofollow_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("last_activity_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_target_domains"),
        sa.UniqueConstraint("domain", name="uq_target_domains_domain"),
    )
    op.create_index(
        "idx_target_domains_status",
        "target_domains",
        ["status", "priority_score"],
        unique=False,
    )

    op.create_table(
        "portal_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("target_domain_id", sa.Integer(), nullable=False),
        sa.Column("backlink_action_id", sa.Integer(), nullable=True),
        sa.Column("workspace_account_id", sa.Integer(), nullable=True),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("platform_name", sa.String(length=120), nullable=False),
        sa.Column("portal_url", sa.Text(), nullable=False),
        sa.Column("login_url", sa.Text(), nullable=True),
        sa.Column("profile_url", sa.Text(), nullable=True),
        sa.Column(
            "auth_method",
            sa.String(length=30),
            server_default="email_otp",
            nullable=False,
        ),
        sa.Column("login_email", sa.String(length=320), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("password_enc", sa.LargeBinary(), nullable=True),
        sa.Column("recovery_notes_enc", sa.LargeBinary(), nullable=True),
        sa.Column("extra_meta_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column(
            "verification_status",
            sa.String(length=30),
            server_default="unverified",
            nullable=False,
        ),
        sa.Column(
            "login_verified",
            sa.Boolean(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "profile_url_verified",
            sa.Boolean(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "backlink_verified",
            sa.Boolean(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("verified_rel", sa.String(length=30), nullable=True),
        sa.Column("verified_by", sa.String(length=120), nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["target_domain_id"],
            ["target_domains.id"],
            name="fk_portal_credentials_target_domain_id_target_domains",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["backlink_action_id"],
            ["backlink_actions.id"],
            name="fk_portal_credentials_backlink_action_id_backlink_actions",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_account_id"],
            ["workspace_accounts.id"],
            name="fk_portal_credentials_workspace_account_id_workspace_accounts",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_portal_credentials"),
        sa.UniqueConstraint("domain", "login_email", name="uq_portal_creds_domain_email"),
    )
    op.create_index(
        "idx_portal_creds_domain_status",
        "portal_credentials",
        ["target_domain_id", "verification_status"],
        unique=False,
    )

    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # Preserve partial unique index uq_prospects_target_no_broken when SQLite batch rebuild runs
    if is_sqlite:
        op.drop_index("uq_prospects_target_no_broken", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.add_column(sa.Column("target_domain_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_prospects_target_domain_id_target_domains",
            "target_domains",
            ["target_domain_id"],
            ["id"],
            ondelete="SET NULL",
        )
    if is_sqlite:
        op.create_index(
            "uq_prospects_target_no_broken",
            "prospects",
            ["target_url"],
            unique=True,
            sqlite_where=sa.text("broken_url IS NULL"),
            postgresql_where=sa.text("broken_url IS NULL"),
        )
    op.create_index(
        "idx_prospects_target_domain_id",
        "prospects",
        ["target_domain_id"],
        unique=False,
    )

    with op.batch_alter_table("backlink_actions") as batch_op:
        batch_op.add_column(sa.Column("target_domain_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_backlink_actions_target_domain_id_target_domains",
            "target_domains",
            ["target_domain_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index(
        "idx_backlink_actions_target_domain_id",
        "backlink_actions",
        ["target_domain_id"],
        unique=False,
    )

    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.add_column(sa.Column("target_domain_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_emails_sent_target_domain_id_target_domains",
            "target_domains",
            ["target_domain_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index(
        "idx_emails_target_domain_id",
        "emails_sent",
        ["target_domain_id"],
        unique=False,
    )

    # Backfill target_domains and target_domain_id across existing rows
    suppressed_domains: set[str] = {
        canonical_domain(str(row[0]))
        for row in bind.execute(
            sa.text("SELECT value FROM suppression_list WHERE entry_type = 'domain'")
        ).fetchall()
        if row[0]
    }

    domain_agg: dict[str, dict[str, Any]] = {}

    def _ensure_agg(dom: str) -> dict[str, Any]:
        entry = domain_agg.get(dom)
        if entry is None:
            entry = {
                "funnels": set(),
                "links_live_count": 0,
                "dofollow_count": 0,
                "engaged": False,
                "active": False,
                "last_activity_at": None,
            }
            domain_agg[dom] = entry
        return entry

    def _bump_ts(entry: dict[str, Any], *vals: Any) -> None:
        for val in vals:
            ts = _parse_ts(val)
            if ts is not None and (
                entry["last_activity_at"] is None or ts > entry["last_activity_at"]
            ):
                entry["last_activity_at"] = ts

    prospect_rows = bind.execute(
        sa.text(
            "SELECT id, domain, target_url, status, link_status, created_at, updated_at FROM prospects"
        )
    ).fetchall()
    prospect_dom_by_id: dict[int, str] = {}
    for pid, raw_dom, target_url, p_status, link_status, c_at, u_at in prospect_rows:
        dom = canonical_domain(str(raw_dom or target_url or ""))
        if not dom:
            continue
        prospect_dom_by_id[int(pid)] = dom
        agg = _ensure_agg(dom)
        _bump_ts(agg, u_at, c_at)
        if p_status == "won" and link_status in {"live", "nofollow"}:
            agg["links_live_count"] += 1
            if link_status == "live":
                agg["dofollow_count"] += 1
        if p_status in {"contacted", "replied", "won"}:
            agg["engaged"] = True
        elif p_status in {"qualified", "drafted"}:
            agg["active"] = True

    action_rows = bind.execute(
        sa.text(
            "SELECT id, funnel, target_domain, target_url, status, rel_attribute, created_at, updated_at "
            "FROM backlink_actions"
        )
    ).fetchall()
    action_dom_by_id: dict[int, str] = {}
    for aid, funnel, raw_dom, target_url, a_status, rel_attr, c_at, u_at in action_rows:
        dom = canonical_domain(str(raw_dom or target_url or ""))
        if not dom:
            continue
        action_dom_by_id[int(aid)] = dom
        agg = _ensure_agg(dom)
        agg["funnels"].add(str(funnel or ""))
        _bump_ts(agg, u_at, c_at)
        if a_status == "verified_live":
            agg["links_live_count"] += 1
            if str(rel_attr or "").lower() in {"dofollow", "live"}:
                agg["dofollow_count"] += 1
            agg["engaged"] = True
        elif a_status in {"pending_approval", "approved", "needs_human_action", "submitted"}:
            agg["active"] = True

    email_rows = bind.execute(
        sa.text("SELECT id, recipient_domain, status, sent_at, created_at FROM emails_sent")
    ).fetchall()
    email_dom_by_id: dict[int, str] = {}
    for eid, raw_dom, e_status, sent_at, c_at in email_rows:
        dom = canonical_domain(str(raw_dom or ""))
        if not dom:
            continue
        email_dom_by_id[int(eid)] = dom
        agg = _ensure_agg(dom)
        _bump_ts(agg, sent_at, c_at)
        if e_status in {"sending", "sent", "bounced_soft", "bounced_hard"}:
            agg["engaged"] = True

    session_rows = bind.execute(
        sa.text("SELECT target_domain, last_used_at, updated_at FROM backlink_browser_sessions")
    ).fetchall()
    for raw_dom, last_used, u_at in session_rows:
        dom = canonical_domain(str(raw_dom or ""))
        if not dom:
            continue
        agg = _ensure_agg(dom)
        agg["active"] = True
        _bump_ts(agg, last_used, u_at)

    for dom, agg in sorted(domain_agg.items()):
        if dom in suppressed_domains:
            dom_status = "suppressed"
        elif agg["links_live_count"] > 0:
            dom_status = "won"
        elif agg["engaged"]:
            dom_status = "engaged"
        elif agg["active"]:
            dom_status = "active"
        else:
            dom_status = "discovered"

        bind.execute(
            sa.text(
                "INSERT INTO target_domains "
                "(domain, site_type, status, priority_score, tags_json, links_live_count, dofollow_count, last_activity_at) "
                "VALUES (:domain, :site_type, :status, 50, '[]', :links_live_count, :dofollow_count, :last_activity_at)"
            ),
            {
                "domain": dom,
                "site_type": _infer_site_type(dom, agg["funnels"]),
                "status": dom_status,
                "links_live_count": int(agg["links_live_count"]),
                "dofollow_count": int(agg["dofollow_count"]),
                "last_activity_at": agg["last_activity_at"],
            },
        )

    domain_id_by_name: dict[str, int] = {
        str(row[1]): int(row[0])
        for row in bind.execute(sa.text("SELECT id, domain FROM target_domains")).fetchall()
    }

    for pid, dom in prospect_dom_by_id.items():
        did = domain_id_by_name.get(dom)
        if did is not None:
            bind.execute(
                sa.text("UPDATE prospects SET target_domain_id = :did WHERE id = :pid"),
                {"did": did, "pid": pid},
            )

    for aid, dom in action_dom_by_id.items():
        did = domain_id_by_name.get(dom)
        if did is not None:
            bind.execute(
                sa.text("UPDATE backlink_actions SET target_domain_id = :did WHERE id = :aid"),
                {"did": did, "aid": aid},
            )

    for eid, dom in email_dom_by_id.items():
        did = domain_id_by_name.get(dom)
        if did is not None:
            bind.execute(
                sa.text("UPDATE emails_sent SET target_domain_id = :did WHERE id = :eid"),
                {"did": did, "eid": eid},
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.drop_index("idx_emails_target_domain_id", table_name="emails_sent")
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint(
            "fk_emails_sent_target_domain_id_target_domains", type_="foreignkey"
        )
        batch_op.drop_column("target_domain_id")

    op.drop_index("idx_backlink_actions_target_domain_id", table_name="backlink_actions")
    with op.batch_alter_table("backlink_actions") as batch_op:
        batch_op.drop_constraint(
            "fk_backlink_actions_target_domain_id_target_domains", type_="foreignkey"
        )
        batch_op.drop_column("target_domain_id")

    op.drop_index("idx_prospects_target_domain_id", table_name="prospects")
    if is_sqlite:
        op.drop_index("uq_prospects_target_no_broken", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.drop_constraint(
            "fk_prospects_target_domain_id_target_domains", type_="foreignkey"
        )
        batch_op.drop_column("target_domain_id")
    if is_sqlite:
        op.create_index(
            "uq_prospects_target_no_broken",
            "prospects",
            ["target_url"],
            unique=True,
            sqlite_where=sa.text("broken_url IS NULL"),
            postgresql_where=sa.text("broken_url IS NULL"),
        )

    op.drop_index("idx_portal_creds_domain_status", table_name="portal_credentials")
    op.drop_table("portal_credentials")

    op.drop_index("idx_target_domains_status", table_name="target_domains")
    op.drop_table("target_domains")
