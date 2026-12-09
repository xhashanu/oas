"""Integration tests for migration 0014 backfill, Domain 360 hub, and Credentials Vault."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import update

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import BacklinkAction, Prospect, utcnow
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    LinkStatus,
    ProspectStatus,
    TargetDomainStatus,
)
from oas.transport.api.app import create_app


async def _fake_resolve_public_host(
    host: str, port: int
) -> list[tuple[int, int, int, str, tuple[str, int]]]:
    _ = host
    return [(2, 1, 6, "", ("93.184.216.34", port))]


def _alembic_cfg(database_url: str) -> AlembicConfig:
    repo_root = Path(__file__).resolve().parents[2]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def test_migration_0014_backfill_target_domains_and_reversible(test_settings: Settings) -> None:
    cfg = _alembic_cfg(test_settings.database_url)
    command.upgrade(cfg, "0013_shared_browser_lease")

    db_path = test_settings.database_url.replace("sqlite+aiosqlite:///", "")
    con = sqlite3.connect(db_path)
    try:
        # Insert legacy rows prior to 0014
        con.execute(
            """
            INSERT INTO prospects (
                domain, target_url, broken_url, contact_email, contact_source,
                contact_confidence, secondary_contacts_json, discovery_mode, status,
                link_status, deliverability_score, created_at, updated_at
            ) VALUES
            ('www.Example.org', 'https://www.Example.org/tools', 'https://dead.org/a', 'a@example.org', 'html', 0.9, '[]', 'broken_link', 'discovered', NULL, 0.9, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
            ('example.org', 'https://example.org/resources', NULL, 'b@example.org', 'html', 0.8, '[]', 'topic_match', 'won', 'live', 0.95, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
        con.execute(
            """
            INSERT INTO backlink_actions (
                funnel, action_type, target_url, canonical_url_key, target_domain,
                status, payload_json, execution_log_json, rel_attribute,
                otp_attempts_used, retry_count, steps_taken, cost_usd,
                created_at, updated_at
            ) VALUES (
                'directory_launchpad', 'directory_submit', 'https://sub.directory.io/submit',
                'https://sub.directory.io/submit', 'www.sub.directory.io',
                'verified_live', '{}', '[]', 'dofollow',
                0, 0, 1, 0.0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            """
        )
        con.execute(
            """
            INSERT INTO emails_sent (
                draft_id, prospect_id, send_source, step_number, template_variant,
                sender_domain, from_email, to_email, recipient_domain,
                subject, message_id, thread_id, status, created_at
            ) VALUES (
                NULL, 1, 'manual', 1, 'default',
                'outreach.org', 'hi@outreach.org', 'a@example.org', 'example.org',
                'Quick note', '<msg-0014-test@outreach.org>', 'thread-0014', 'sent', CURRENT_TIMESTAMP
            )
            """
        )
        con.commit()
    finally:
        con.close()

    # Upgrade to head (0014_domain_centric_and_vault) and verify canonical backfill
    command.upgrade(cfg, "head")

    con = sqlite3.connect(db_path)
    try:
        doms = {
            row[1]: (row[0], row[2], row[3])
            for row in con.execute(
                "SELECT id, domain, status, links_live_count FROM target_domains"
            ).fetchall()
        }
        assert "example.org" in doms
        assert "sub.directory.io" in doms
        assert doms["example.org"][1] == TargetDomainStatus.WON.value
        assert doms["example.org"][2] >= 1
        assert doms["sub.directory.io"][2] >= 1

        prospect_dom_ids = [
            r[0] for r in con.execute("SELECT target_domain_id FROM prospects ORDER BY id").fetchall()
        ]
        assert prospect_dom_ids == [doms["example.org"][0], doms["example.org"][0]]

        action_dom_id = con.execute(
            "SELECT target_domain_id FROM backlink_actions LIMIT 1"
        ).fetchone()[0]
        assert action_dom_id == doms["sub.directory.io"][0]

        email_dom_id = con.execute(
            "SELECT target_domain_id FROM emails_sent LIMIT 1"
        ).fetchone()[0]
        assert email_dom_id == doms["example.org"][0]
    finally:
        con.close()

    # Verify clean downgrade back to 0013 (preserving uq_prospects_target_no_broken) and re-upgrade
    command.downgrade(cfg, "0013_shared_browser_lease")
    command.upgrade(cfg, "head")


async def test_domains_and_360_next_best_plays_api(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)

    # Seed realistic prospects & backlink actions covering multiple Next Best Plays
    async with container.uow_factory() as uow:
        p_edu = Prospect(
            domain="physics-blog.edu",
            target_url="https://physics-blog.edu/resources",
            broken_url="https://old-calc.org/dead",
            suggested_tool_url="https://toolbox24.org/torque-converter",
            contact_email="prof@physics-blog.edu",
            contact_name="Dr. Curie",
            contact_confidence=0.92,
            email_verification_status="verified",
            deliverability_score=0.92,
            status=ProspectStatus.DISCOVERED.value,
        )
        p_stale = Prospect(
            domain="stale-link.org",
            target_url="https://stale-link.org/links",
            contact_email=None,
            status=ProspectStatus.WON.value,
            link_status=LinkStatus.LIVE.value,
            link_verified_at=utcnow() - timedelta(days=20),
        )
        uow.session.add(p_edu)
        uow.session.add(p_stale)
        await uow.session.flush()
        p_edu_id = int(p_edu.id)
        p_stale_id = int(p_stale.id)

        await uow.domain_intel.upsert_intel(
            "physics-blog.edu",
            mx_provider="google",
            is_catch_all=False,
            learned_pattern="{first}@physics-blog.edu",
            pattern_confidence=0.88,
        )

        stale_action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://stale-link.org/submit",
            canonical_url_key="https://stale-link.org/submit",
            target_domain="stale-link.org",
            status=BacklinkActionStatus.VERIFIED_LIVE.value,
            rel_attribute="dofollow",
        )
        await uow.session.execute(
            update(BacklinkAction)
            .where(BacklinkAction.id == stale_action["id"])
            .values(
                result_url="https://stale-link.org/tool/toolbox24",
                verified_at=utcnow() - timedelta(days=20),
            )
        )
        await uow.session.execute(
            update(Prospect)
            .where(Prospect.id == p_stale_id)
            .values(updated_at=utcnow() - timedelta(days=20))
        )
        await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://directory-site.io/submit",
            canonical_url_key="https://directory-site.io/submit",
            target_domain="directory-site.io",
            status=BacklinkActionStatus.DISCOVERED.value,
        )

    with patch(
        "oas.services.credential_service.resolve_and_validate_host",
        side_effect=_fake_resolve_public_host,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
            )
            assert login.status_code == 200
            dash_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            d_edu = await client.post(
                "/api/v1/domains",
                headers=dash_headers,
                json={
                    "domain": "www.physics-blog.edu",
                    "display_name": "Physics Blog Edu",
                    "priority_score": 88,
                    "tags": ["edu", "physics"],
                },
            )
            assert d_edu.status_code == 200
            edu_id = d_edu.json()["id"]
            assert d_edu.json()["domain"] == "physics-blog.edu"

            d_stale = await client.post(
                "/api/v1/domains",
                headers=dash_headers,
                json={"domain": "stale-link.org", "site_type": "directory"},
            )
            assert d_stale.status_code == 200
            stale_id = d_stale.json()["id"]

            d_dir = await client.post(
                "/api/v1/domains",
                headers=dash_headers,
                json={"domain": "directory-site.io", "site_type": "directory"},
            )
            assert d_dir.status_code == 200
            dir_id = d_dir.json()["id"]

            # List domains + presets
            all_list = await client.get("/api/v1/domains", headers=dash_headers)
            assert all_list.status_code == 200
            assert all_list.json()["summary"]["total_domains"] >= 3

            email_ready = await client.get(
                "/api/v1/domains?preset=email_ready", headers=dash_headers
            )
            assert email_ready.status_code == 200
            assert any(item["domain"] == "physics-blog.edu" for item in email_ready.json()["domains"])

            # Domain 360 for physics-blog.edu
            edu_360 = await client.get(f"/api/v1/domains/{edu_id}", headers=dash_headers)
            assert edu_360.status_code == 200
            payload = edu_360.json()
            assert payload["domain"]["email_intel"]["mx_provider"] == "google"
            assert payload["domain"]["email_intel"]["learned_pattern"] == "{first}@physics-blog.edu"
            assert any(c["email"] == "prof@physics-blog.edu" for c in payload["contacts"])
            play_codes = {p["code"] for p in payload["next_plays"]}
            assert "generate_draft" in play_codes

            # Domain 360 for directory-site.io -> run directory submission play
            dir_360 = await client.get(f"/api/v1/domains/{dir_id}", headers=dash_headers)
            assert dir_360.status_code == 200
            dir_codes = {p["code"] for p in dir_360.json()["next_plays"]}
            assert "run_directory_submit" in dir_codes

            # Domain 360 for stale-link.org -> stale live link check >14d play
            stale_360 = await client.get(f"/api/v1/domains/{stale_id}", headers=dash_headers)
            assert stale_360.status_code == 200
            stale_codes = {p["code"] for p in stale_360.json()["next_plays"]}
            assert "verify_live_links" in stale_codes

            # Patch domain notes, tags, status
            upd = await client.patch(
                f"/api/v1/domains/{edu_id}",
                headers=dash_headers,
                json={
                    "status": TargetDomainStatus.ACTIVE.value,
                    "notes": "Reached out to Dr. Curie",
                    "priority_score": 95,
                    "tags": ["edu", "tier1"],
                },
            )
            assert upd.status_code == 200
            assert upd.json()["status"] == "active"
            assert upd.json()["priority_score"] == 95
            assert upd.json()["tags"] == ["edu", "tier1"]
            assert p_edu_id > 0


async def test_portal_credentials_vault_security_autocapture_and_verify(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    with patch(
        "oas.services.credential_service.resolve_and_validate_host",
        side_effect=_fake_resolve_public_host,
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
            )
            assert login.status_code == 200
            dash_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Create credential with encrypted password and recovery notes
            created_resp = await client.post(
                "/api/v1/credentials",
                headers=dash_headers,
                json={
                    "platform_name": "Futurepedia",
                    "portal_url": "https://www.futurepedia.io/submit-tool",
                    "login_url": "https://www.futurepedia.io/login",
                    "profile_url": "https://www.futurepedia.io/tool/toolbox24",
                    "auth_method": "password",
                    "login_email": "ops@toolbox24.org",
                    "username": "toolbox24",
                    "password": "VaultTopSecret!99",
                    "recovery_notes": "BackupCode-42",
                },
            )
            assert created_resp.status_code == 200
            cred = created_resp.json()
            cred_id = cred["id"]
            assert cred["has_password"] is True
            assert cred["password_mask"] == "••••••••"
            assert "VaultTopSecret!99" not in created_resp.text
            assert "BackupCode-42" not in created_resp.text

            # 2. List & Domain 360 NEVER leak plaintext secrets
            list_resp = await client.get("/api/v1/credentials", headers=dash_headers)
            assert list_resp.status_code == 200
            assert "VaultTopSecret!99" not in list_resp.text
            assert "BackupCode-42" not in list_resp.text

            d360_resp = await client.get(
                f"/api/v1/domains/{cred['target_domain_id']}", headers=dash_headers
            )
            assert d360_resp.status_code == 200
            assert "VaultTopSecret!99" not in d360_resp.text

            # 3. Reveal with OAS_AGENT_KEY MUST return 403
            agent_reveal = await client.post(
                f"/api/v1/credentials/{cred_id}/reveal",
                headers=agent_headers,
            )
            assert agent_reveal.status_code == 403

            # 4. Reveal with dashboard JWT succeeds with Cache-Control: no-store & audit_log entry
            owner_reveal = await client.post(
                f"/api/v1/credentials/{cred_id}/reveal",
                headers=dash_headers,
            )
            assert owner_reveal.status_code == 200
            assert owner_reveal.headers.get("cache-control") == "no-store"
            rev_data = owner_reveal.json()
            assert rev_data["password"] == "VaultTopSecret!99"
            assert rev_data["recovery_notes"] == "BackupCode-42"

            audit_resp = await client.get("/api/v1/audit?limit=20", headers=dash_headers)
            assert audit_resp.status_code == 200
            assert any(
                item["action"] == "credential.revealed"
                and str(item["entity_id"]) == str(cred_id)
                for item in audit_resp.json()["items"]
            )

            # 5. Auto-capture hook from backlink action creates unverified credential & updates overview
            async with container.uow_factory() as uow:
                act, _ = await uow.backlinks.create_or_get(
                    funnel=BacklinkFunnel.BRAND_PROFILE.value,
                    action_type=BacklinkActionType.PROFILE_CREATE.value,
                    target_url="https://alternativeto.net/register",
                    canonical_url_key="https://alternativeto.net/register",
                    target_domain="alternativeto.net",
                    status=BacklinkActionStatus.SUBMITTED.value,
                )
                act["result_url"] = "https://alternativeto.net/software/toolbox24/"
            captured = await container.credentials.capture_from_backlink_action(
                action=act,
                login_email="ops@toolbox24.org",
                platform_name="AlternativeTo",
                password="AutoCaptured!Password1",
            )
            assert captured is not None
            assert captured["verification_status"] == "unverified"
            assert captured["has_password"] is True

            ov_resp = await client.get("/api/v1/overview", headers=dash_headers)
            assert ov_resp.status_code == 200
            ov = ov_resp.json()
            assert ov["vault_summary"]["unverified"] >= 2
            assert ov["pending_actions"]["unverified_profiles"] >= 2

            # 6. Manual verify + live link check updates target_domains.links_live_count & dofollow_count
            mock_http_resp = SimpleNamespace(
                status_code=200,
                url="https://www.futurepedia.io/tool/toolbox24",
                text='<html><body><a href="https://toolbox24.org/length-converter">Toolbox24</a></body></html>',
            )
            mock_lychee_res = {
                "status": LinkStatus.LIVE.value,
                "found_url": "https://toolbox24.org/length-converter",
                "engine": "lychee",
                "found_urls": ["https://toolbox24.org/length-converter"],
                "broken_target_urls": [],
            }
            with (
                patch.object(
                    container.credentials._http,  # type: ignore[union-attr]
                    "get",
                    new=AsyncMock(return_value=mock_http_resp),
                ),
                patch.object(
                    container.credentials._lychee,  # type: ignore[union-attr]
                    "verify_domain_backlinks",
                    new=AsyncMock(return_value=mock_lychee_res),
                ),
            ):
                verify_resp = await client.post(
                    f"/api/v1/credentials/{cred_id}/verify",
                    headers=dash_headers,
                    json={"login_verified": True, "run_live_link_check": True},
                )
            assert verify_resp.status_code == 200
            v_body = verify_resp.json()
            assert v_body["credential"]["verification_status"] == "live_verified"
            assert v_body["credential"]["login_verified"] is True
            assert v_body["credential"]["profile_url_verified"] is True
            assert v_body["credential"]["backlink_verified"] is True
            assert v_body["credential"]["verified_rel"] == "dofollow"

            domain_after = await client.get(
                f"/api/v1/domains/{cred['target_domain_id']}", headers=dash_headers
            )
            assert domain_after.status_code == 200
            assert domain_after.json()["domain"]["links_live_count"] >= 1
            assert domain_after.json()["domain"]["dofollow_count"] >= 1
