"""Integration tests for Tier B workflows and all 7 edge-case/bug patches."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import EmailSent, Reply, utcnow
from oas.domain.enums import (
    AccountRole,
    AccountStatus,
    EmailVerificationStatus,
    ProspectStatus,
)
from oas.domain.errors import ConflictError
from oas.infra.email_verifier import EmailVerifier
from oas.infra.http_safe import SafeHttpClient
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.search_providers import SearchResult
from oas.infra.seo_intel_provider import BacklinkPage, SerpEntry
from oas.services.discovery_service import DiscoveryService
from oas.services.email_verification_service import EmailVerificationService


async def _activate_outreach_account(
    container: ServiceContainer,
    *,
    label: str,
    email_address: str,
    domain: str,
    mx_provider: str,
    daily_cap: int = 10,
) -> dict[str, object]:
    acct = await container.workspaces.create_oauth_account(
        label=label,
        email_address=email_address,
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id=f"ws-{label}",
    )
    enc = container.vault.encrypt_json(
        {
            "client_id": "cid",
            "client_secret": "csec",
            "access_token": "tok",
            "refresh_token": "rtok",
        }
    )
    async with container.uow_factory() as uow:
        await uow.workspaces.update_fields(
            int(acct["id"]),
            encrypted_creds=enc,
            token_expires_at=utcnow() + timedelta(hours=1),
            status=AccountStatus.ACTIVE.value,
            daily_cap=daily_cap,
        )
        await uow.domain_intel.upsert_intel(domain, mx_provider=mx_provider)
    return acct


async def test_verification_dynamic_score_not_cached_stale_and_credit_gate(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    async def _mx(domain: str) -> tuple[list[str], str]:
        if domain == "ws.edu":
            return ["aspmx.l.google.com"], "google_workspace"
        return ["small-host.org"], "implicit_a"

    cfg = migrated_settings.model_copy(
        update={
            "reoon_api_key": SecretStr("reoon-k"),
            "verify_api_min_pre_score": 0.35,
        }
    )
    verifier = EmailVerifier(reoon_api_key="reoon-k", mx_resolver=_mx)
    svc = EmailVerificationService(settings=cfg, uow_factory=container.uow_factory, verifier=verifier)

    # 1) Low-probability role_fallback on implicit_a skips Tier 2 API credit
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
            return_value=httpx.Response(200, json={"status": "safe", "is_safe_to_send": True})
        )
        low_res = await svc.verify_email(
            "info@small-host.org",
            contact_source="role_fallback",
            contact_confidence=0.20,
        )
        assert low_res.status == EmailVerificationStatus.GUESS
        assert "skipped_low_pre_score" in low_res.detail
        assert route.call_count == 0

    # 2) Verified email cached with intrinsic-only fields -> score recomputes dynamically per caller source
    with respx.mock(assert_all_called=True) as router:
        router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
            return_value=httpx.Response(
                200, json={"status": "safe", "is_safe_to_send": True, "is_catch_all": False}
            )
        )
        first = await svc.verify_email(
            "jane.doe@ws.edu",
            contact_source="pattern_guess",
            contact_confidence=0.45,
        )
        assert first.status == EmailVerificationStatus.VERIFIED

        upgraded = await svc.verify_email(
            "jane.doe@ws.edu",
            contact_source="mailto",
            contact_confidence=0.95,
            contact_name="Jane Doe",
        )
        assert upgraded.cached is True
        assert upgraded.deliverability_score > first.deliverability_score


async def test_auto_rotation_mx_affinity_persists_draft_account_and_pins_followups(
    container: ServiceContainer,
) -> None:
    acct_gw = await _activate_outreach_account(
        container,
        label="outreach-gw",
        email_address="team@gw-sender.org",
        domain="gw-sender.org",
        mx_provider="google_workspace",
        daily_cap=20,
    )
    acct_m365 = await _activate_outreach_account(
        container,
        label="outreach-m365",
        email_address="team@m365-sender.org",
        domain="m365-sender.org",
        mx_provider="microsoft_365",
        daily_cap=20,
    )

    p_m365 = await container.prospects.create_prospect(
        target_url="https://corp-a.org/links",
        contact_email="lead@corp-a.org",
        broken_url="https://dead.example/a",
        suggested_tool_url="https://toolbox24.org/torque-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="rot-1",
    )
    p_gw = await container.prospects.create_prospect(
        target_url="https://uni-b.edu/links",
        contact_email="prof@uni-b.edu",
        broken_url="https://dead.example/b",
        suggested_tool_url="https://toolbox24.org/pressure-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="rot-2",
    )
    async with container.uow_factory() as uow:
        await uow.prospects.update_fields(
            int(p_m365["id"]),
            email_verification_status=EmailVerificationStatus.VERIFIED.value,
            email_mx_provider="microsoft_365",
            email_verified_at=utcnow(),
        )
        await uow.prospects.update_fields(
            int(p_gw["id"]),
            email_verification_status=EmailVerificationStatus.VERIFIED.value,
            email_mx_provider="google_workspace",
            email_verified_at=utcnow(),
        )

    d_m365 = await container.drafts.create_draft(
        prospect_id=int(p_m365["id"]),
        step_number=1,
        sender_domain="toolbox24.org",
        actor_id="hermes",
        actor_scope="agent:mcp",
        correlation_id="rot-d1",
    )
    d_gw = await container.drafts.create_draft(
        prospect_id=int(p_gw["id"]),
        step_number=1,
        sender_domain="toolbox24.org",
        actor_id="hermes",
        actor_scope="agent:mcp",
        correlation_id="rot-d2",
    )
    await container.drafts.approve_draft(
        int(d_m365["id"]), actor_id="owner", actor_scopes={"outreach:approve"}, correlation_id="a1"
    )
    await container.drafts.approve_draft(
        int(d_gw["id"]), actor_id="owner", actor_scopes={"outreach:approve"}, correlation_id="a2"
    )

    queued = await container.outreach.enqueue_approved_sends(
        account_label="auto",
        limit=10,
        actor_id="mcp:hermes",
        actor_scope="agent:mcp",
        correlation_id="rot-q",
    )
    assert queued["mode"] == "auto"
    assert queued["enqueued"] == 2
    assert queued["account_assignments"] == {"outreach-m365": 1, "outreach-gw": 1}

    async with container.uow_factory() as uow:
        refreshed_m365 = await uow.drafts.get_by_id(int(d_m365["id"]))
        refreshed_gw = await uow.drafts.get_by_id(int(d_gw["id"]))
    assert refreshed_m365 is not None and refreshed_gw is not None
    assert refreshed_m365["workspace_account_id"] == int(acct_m365["id"])
    assert refreshed_m365["sender_domain"] == "m365-sender.org"
    assert refreshed_gw["workspace_account_id"] == int(acct_gw["id"])
    assert refreshed_gw["sender_domain"] == "gw-sender.org"

    # Mismatch guard rejects dispatching a draft assigned to acct_m365 via acct_gw
    with pytest.raises(ConflictError, match="assigned to workspace account"):
        await container.outreach.execute_send_job(
            draft_id=int(d_m365["id"]),
            account_id=int(acct_gw["id"]),
        )


async def test_followup_batch_step2_step3_cooldown_exclusion_and_exact_ab_attribution(
    container: ServiceContainer,
) -> None:
    acct = await _activate_outreach_account(
        container,
        label="outreach-ab",
        email_address="sender@toolbox24.org",
        domain="toolbox24.org",
        mx_provider="google_workspace",
        daily_cap=50,
    )
    await container.config.update_config(
        {"max_contacts_per_domain": 1, "followup_wait_days": 3, "daily_draft_cap": 10},
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="ab-cfg",
    )

    p1 = await container.prospects.create_prospect(
        target_url="https://shared.edu/page1",
        contact_email="alice@shared.edu",
        broken_url="https://dead.example/1",
        suggested_tool_url="https://toolbox24.org/torque-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="ab-p1",
    )
    p2 = await container.prospects.create_prospect(
        target_url="https://other.edu/page2",
        contact_email="bob@other.edu",
        broken_url="https://dead.example/2",
        suggested_tool_url="https://toolbox24.org/pressure-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="ab-p2",
    )
    old_ts = utcnow() - timedelta(days=6)
    async with container.uow_factory() as uow:
        await uow.prospects.update_fields(
            int(p1["id"]),
            status=ProspectStatus.WON.value,
            email_verification_status=EmailVerificationStatus.VERIFIED.value,
        )
        await uow.prospects.update_fields(
            int(p2["id"]),
            status=ProspectStatus.CONTACTED.value,
            email_verification_status=EmailVerificationStatus.VERIFIED.value,
        )
        # p1 received Step 1 (default) AND Step 2 (concise_nudge), then won -> last-touch is concise_nudge
        e1 = EmailSent(
            prospect_id=int(p1["id"]),
            workspace_account_id=int(acct["id"]),
            send_source="campaign",
            step_number=1,
            template_variant="default",
            sender_domain="toolbox24.org",
            from_email="sender@toolbox24.org",
            to_email="alice@shared.edu",
            recipient_domain="shared.edu",
            subject="S1",
            message_id="<m1@toolbox24.org>",
            thread_id="<m1@toolbox24.org>",
            status="sent",
            sent_at=old_ts - timedelta(days=5),
        )
        e2 = EmailSent(
            prospect_id=int(p1["id"]),
            workspace_account_id=int(acct["id"]),
            send_source="campaign",
            step_number=2,
            template_variant="concise_nudge",
            sender_domain="toolbox24.org",
            from_email="sender@toolbox24.org",
            to_email="alice@shared.edu",
            recipient_domain="shared.edu",
            subject="S2",
            message_id="<m2@toolbox24.org>",
            thread_id="<m1@toolbox24.org>",
            status="sent",
            sent_at=old_ts,
        )
        # p2 received Step 2 (value_first) 6d ago with no reply -> eligible for Step 3!
        e3 = EmailSent(
            prospect_id=int(p2["id"]),
            workspace_account_id=int(acct["id"]),
            send_source="campaign",
            step_number=2,
            template_variant="value_first",
            sender_domain="toolbox24.org",
            from_email="sender@toolbox24.org",
            to_email="bob@other.edu",
            recipient_domain="other.edu",
            subject="S2b",
            message_id="<m3@toolbox24.org>",
            thread_id="<m3@toolbox24.org>",
            status="sent",
            sent_at=old_ts,
        )
        uow.session.add_all([e1, e2, e3])
        await uow.session.flush()

        # OOO reply on e1 must be excluded; positive reply linked to e2 credits concise_nudge only
        uow.session.add_all(
            [
                Reply(
                    email_sent_id=e1.id,
                    prospect_id=int(p1["id"]),
                    workspace_account_id=int(acct["id"]),
                    gmail_message_id="gm-ooo",
                    message_id="<ooo@shared.edu>",
                    from_email="alice@shared.edu",
                    subject="OOO",
                    body_text="Out of office",
                    classification="ooo",
                    confidence=0.99,
                    received_at=old_ts + timedelta(hours=1),
                ),
                Reply(
                    email_sent_id=e2.id,
                    prospect_id=int(p1["id"]),
                    workspace_account_id=int(acct["id"]),
                    gmail_message_id="gm-pos",
                    message_id="<pos@shared.edu>",
                    from_email="alice@shared.edu",
                    subject="Re: S2",
                    body_text="Added your link!",
                    classification="positive",
                    confidence=0.98,
                    received_at=old_ts + timedelta(hours=2),
                ),
            ]
        )

    # Automated follow-up batch drafts Step 3 for p2 even with max_contacts_per_domain=1
    batch = await container.drafts.run_followup_draft_batch(limit=10, template_variant="auto")
    assert batch["drafts_created"] == 1
    assert batch["by_step"]["3"] == 1

    overview = await container.reporting.get_overview_metrics(period_days=28)
    by_var = {r["template_variant"]: r for r in overview["template_attribution"]["current"]["by_variant"]}
    assert by_var["default"]["replies"] == 0
    assert by_var["default"]["wins"] == 0
    assert by_var["concise_nudge"]["replies"] == 1
    assert by_var["concise_nudge"]["wins"] == 1


async def test_expanded_discovery_brand_mention_competitor_and_partial_null_index(
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", lambda _h, _p: _async_ip())
    cfg = migrated_settings.model_copy(
        update={
            "brand_mention_exclude_domains": ["toolbox24.at"],
        }
    )
    c = build_container(cfg)
    try:
        safe_http = SafeHttpClient(resolve_host_override=True)

        class _FakeSearch:
            configured_providers = ["fake"]

            async def search(self, query: str, limit: int = 10, **_kw: object) -> list[SearchResult]:
                _ = (limit, _kw)
                if "Toolbox24" in query:
                    return [
                        SearchResult(url="https://toolbox24.at/about", title="AT", snippet="", rank=1, provider="fake"),
                        SearchResult(url="https://blog.example.org/tools", title="Blog", snippet="", rank=2, provider="fake"),
                        SearchResult(url="https://already.example.org/links", title="Linked", snippet="", rank=3, provider="fake"),
                    ]
                return []

        class _FakeIntel:
            provider_name = "dataforseo"

            def is_configured(self) -> bool:
                return True

            async def fetch_serp_competitors(self, keyword: str, limit: int = 10, **_kw: object) -> list[SerpEntry]:
                _ = (keyword, limit, _kw)
                return [SerpEntry(rank=1, url="https://competitor.example/calc", domain="competitor.example", title="Comp", description="", provider="dataforseo")]

            async def fetch_backlink_pages(self, target_domain: str, limit: int = 20, **_kw: object) -> list[BacklinkPage]:
                _ = (target_domain, limit, _kw)
                return [
                    BacklinkPage(
                        url_from="https://physics.example.edu/resources",
                        domain_from="physics.example.edu",
                        url_to="https://competitor.example/calc",
                        anchor="torque calculator",
                        page_from_title="Physics Resources",
                        is_broken=True,
                        dofollow=True,
                        provider="dataforseo",
                    )
                ]

        disc = DiscoveryService(
            uow_factory=c.uow_factory,
            http_client=safe_http,
            search_router=_FakeSearch(),  # type: ignore[arg-type]
            catalog=c.catalog,
            bus=c.bus,
            settings=cfg,
            lychee_adapter=LycheeAdapter(
                binary="missing-lychee",
                cache_dir=tmp_path / "lychee",
                http_client=safe_http,
            ),
            seo_intel=_FakeIntel(),  # type: ignore[arg-type]
        )

        blog_html = """
        <html><head><title>Pressure &amp; Torque Tools</title></head>
        <body>
          <h2>Conversion Utilities</h2>
          <p>We like Toolbox24 (toolbox24.org) for quick pascal to psi pressure converter math.</p>
          <a href="mailto:editor@blog.example.org">Editor</a>
        </body></html>
        """
        linked_html = """
        <html><head><title>Linked</title></head>
        <body><a href="https://toolbox24.org/torque-converter">Toolbox24</a></body></html>
        """
        comp_res_html = """
        <html><head><title>Physics Links</title></head>
        <body>
          <h2>Torque Mechanics</h2>
          <p>Useful <a href="https://dead-comp.example/torque">old tool</a> here.</p>
          <a href="mailto:curator@physics.example.edu">Curator</a>
        </body></html>
        """

        with respx.mock(assert_all_called=False) as router:
            router.get("https://blog.example.org/tools").mock(
                return_value=httpx.Response(200, text=blog_html)
            )
            router.get("https://already.example.org/links").mock(
                return_value=httpx.Response(200, text=linked_html)
            )
            router.get("https://physics.example.edu/resources").mock(
                return_value=httpx.Response(200, text=comp_res_html)
            )
            router.head("https://dead-comp.example/torque").mock(
                return_value=httpx.Response(404)
            )
            router.head("https://toolbox24.org/torque-converter").mock(
                return_value=httpx.Response(200)
            )

            bm1 = await disc.discover_unlinked_brand_mentions(persist=True)
            assert bm1["prospects_created"] == 1
            assert bm1["skipped_already_linked"] == 1
            assert bm1["skipped_noise"] >= 1
            assert bm1["prospects"][0]["discovery_mode"] == "brand_mention"

            # Repeat brand mention run hits partial unique index uq_prospects_target_no_broken cleanly (0 dupes)
            bm2 = await disc.discover_unlinked_brand_mentions(persist=True)
            assert bm2["prospects_created"] == 0

            comp = await disc.discover_competitor_resources(
                keyword_or_domain="torque converter",
                persist=True,
            )
            assert comp["prospects_created"] == 1
            assert comp["prospects"][0]["discovery_mode"] == "competitor_resource"
    finally:
        await c.close()


async def _async_ip() -> str:
    return "93.184.216.34"
