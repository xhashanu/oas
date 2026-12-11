"""Integration tests for multi-funnel backlinks REST API, GitHub PRs, link_verify, and screenshots."""

from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import patch

import httpx
import respx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import Prospect
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    ProspectStatus,
)
from oas.infra.search_providers import SearchResult
from oas.runtime.worker import WorkerRuntime
from oas.transport.api.app import create_app


async def test_backlink_funnels_api_rbac_github_pr_link_verify_and_screenshots(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    migrated_settings.github_token = migrated_settings.api_key  # type: ignore[assignment]
    migrated_settings.github_repo = "xhashanu/toolbox24"
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.brand_kit_assets_dir = tmp_path / "brand_assets"
    migrated_settings.brand_kit_seed_path = tmp_path / "brand_kit.json"
    container.github._token = "ghp_test_token"
    container.github._repo = "xhashanu/toolbox24"

    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert login_resp.status_code == 200
        dash_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

        # Brand Kit GET/PUT + Asset upload stay isolated from RuntimeConfig
        kit_resp = await client.get("/api/v1/backlinks/brand-kit", headers=dash_headers)
        assert kit_resp.status_code == 200
        assert kit_resp.json()["site_name"] == "Toolbox24"

        upd_kit = await client.put(
            "/api/v1/backlinks/brand-kit",
            headers=dash_headers,
            json={"tagline": "Instant free converters and utilities"},
        )
        assert upd_kit.status_code == 200
        assert upd_kit.json()["tagline"] == "Instant free converters and utilities"

        upload_resp = await client.post(
            "/api/v1/backlinks/brand-kit/assets?kind=logo",
            headers=dash_headers,
            files={"file": ("logo.png", b"\x89PNG\r\n\x1a\nlogo", "image/png")},
        )
        assert upload_resp.status_code == 200
        logo_name = upload_resp.json()["filename"]
        asset_resp = await client.get(
            f"/api/v1/backlinks/brand-kit/assets/{logo_name}", headers=dash_headers
        )
        assert asset_resp.status_code == 200

        # Agent prepares an action with utm_source; second call with normalized URL deduplicates
        with patch(
            "oas.services.backlink_funnel_service.resolve_and_validate_host",
            return_value="93.184.216.34",
        ):
            prep1 = await client.post(
                "/api/v1/backlinks/actions",
                headers=agent_headers,
                json={
                    "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    "action_type": BacklinkActionType.DIRECTORY_SUBMIT.value,
                    "target_url": "http://www.Example.com/submit/?utm_source=test",
                    "payload": {"directory_name": "ExampleDir"},
                },
            )
            assert prep1.status_code == 200
            assert prep1.json()["created"] is True
            dir_action_id = int(prep1.json()["action"]["id"])

            prep2 = await client.post(
                "/api/v1/backlinks/actions",
                headers=agent_headers,
                json={
                    "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    "action_type": BacklinkActionType.DIRECTORY_SUBMIT.value,
                    "target_url": "https://example.com/submit",
                    "payload": {"directory_name": "ExampleDir"},
                },
            )
            assert prep2.status_code == 200
            assert prep2.json()["created"] is False
            assert int(prep2.json()["action"]["id"]) == dir_action_id

        # Agent CANNOT approve or complete manually
        agent_approve = await client.post(
            f"/api/v1/backlinks/actions/{dir_action_id}/approve",
            headers=agent_headers,
        )
        assert agent_approve.status_code == 403

        # Screenshot requires dashboard:read JWT auth
        shot_dir = (tmp_path / "shots").resolve()
        shot_dir.mkdir(parents=True, exist_ok=True)
        (shot_dir / f"action_{dir_action_id}.png").write_bytes(b"\x89PNG\r\n\x1a\nproof")
        async with container.uow_factory() as uow:
            await uow.backlinks.update_fields(
                dir_action_id, screenshot_path=f"action_{dir_action_id}.png"
            )
        assert (
            await client.get(f"/api/v1/backlinks/actions/{dir_action_id}/screenshot")
        ).status_code == 401
        shot_ok = await client.get(
            f"/api/v1/backlinks/actions/{dir_action_id}/screenshot",
            headers=dash_headers,
        )
        assert shot_ok.status_code == 200
        assert shot_ok.content.startswith(b"\x89PNG")

        # Promote a prospect with contact_form_urls -> Funnel 2 (contact_form)
        async with container.uow_factory() as uow:
            p, _ = await uow.prospects.create_or_get(
                Prospect(
                    domain="resources.edu",
                    target_url="https://resources.edu/tools",
                    broken_url="https://dead.org/conv",
                    status=ProspectStatus.NEEDS_REVIEW.value,
                    notes='{"contact_form_urls": ["https://resources.edu/contact"]}',
                )
            )
        with patch(
            "oas.services.backlink_funnel_service.resolve_and_validate_host",
            return_value="93.184.216.34",
        ):
            promo_resp = await client.post(
                f"/api/v1/prospects/{p['id']}/to-contact-form",
                headers=dash_headers,
            )
        assert promo_resp.status_code == 200
        assert promo_resp.json()["action"]["funnel"] == BacklinkFunnel.CONTACT_FORM.value

        # Funnel 3 (github_awesome) discovery -> owner approve -> worker executes fork PR -> link_verify
        with (
            respx.mock(assert_all_called=False) as gh_mock,
            patch(
                "oas.services.backlink_funnel_service.resolve_and_validate_host",
                return_value="140.82.114.4",
            ),
            patch.object(
                container.backlinks._search,
                "search",
                return_value=[
                    SearchResult(
                        url="https://github.com/sindresorhus/awesome-tools",
                        title="awesome-tools",
                        snippet="Curated tools list",
                        rank=1,
                        provider="mock",
                    )
                ],
            ),
        ):
            readme_b64 = base64.b64encode(b"# Awesome Tools\n").decode("ascii")
            gh_mock.get("https://api.github.com/repos/sindresorhus/awesome-tools").mock(
                return_value=httpx.Response(
                    200,
                    json={"default_branch": "main", "stargazers_count": 500, "description": "List"},
                )
            )
            gh_mock.get(
                "https://api.github.com/repos/sindresorhus/awesome-tools/contents/CONTRIBUTING.md"
            ).mock(return_value=httpx.Response(404))
            gh_mock.get(
                "https://api.github.com/repos/sindresorhus/awesome-tools/contents/contributing.md"
            ).mock(return_value=httpx.Response(404))
            gh_mock.get(
                "https://api.github.com/repos/sindresorhus/awesome-tools/contents/README.md"
            ).mock(return_value=httpx.Response(200, json={"sha": "sha1", "content": readme_b64}))

            disc_resp = await client.post(
                "/api/v1/backlinks/discover",
                headers=dash_headers,
                json={"funnel": BacklinkFunnel.GITHUB_AWESOME.value, "seed_topic": "converters", "limit": 5},
            )
            assert disc_resp.status_code == 200
            assert disc_resp.json()["created"] == 1
            gh_action_id = int(disc_resp.json()["actions"][0]["id"])

            app_resp = await client.post(
                f"/api/v1/backlinks/actions/{gh_action_id}/approve",
                headers=dash_headers,
                json={"enqueue_execution": True},
            )
            assert app_resp.status_code == 200
            exec_job_id = int(app_resp.json()["job"]["id"])

            gh_mock.get(
                "https://api.github.com/repos/sindresorhus/awesome-tools/git/ref/heads/main"
            ).mock(return_value=httpx.Response(200, json={"object": {"sha": "base_sha_1"}}))
            gh_mock.post("https://api.github.com/repos/sindresorhus/awesome-tools/forks").mock(
                return_value=httpx.Response(
                    202,
                    json={"full_name": "xhashanu/awesome-tools", "owner": {"login": "xhashanu"}},
                )
            )
            gh_mock.post("https://api.github.com/repos/xhashanu/awesome-tools/git/refs").mock(
                return_value=httpx.Response(201, json={"ref": "refs/heads/add-toolbox24-org"})
            )
            gh_mock.get(
                "https://api.github.com/repos/xhashanu/awesome-tools/contents/README.md"
            ).mock(return_value=httpx.Response(200, json={"sha": "fork_sha_1", "content": readme_b64}))
            gh_mock.put(
                "https://api.github.com/repos/xhashanu/awesome-tools/contents/README.md"
            ).mock(return_value=httpx.Response(200, json={"commit": {"sha": "c1"}}))
            gh_mock.post("https://api.github.com/repos/sindresorhus/awesome-tools/pulls").mock(
                return_value=httpx.Response(
                    201,
                    json={
                        "number": 42,
                        "html_url": "https://github.com/sindresorhus/awesome-tools/pull/42",
                        "draft": True,
                    },
                )
            )

            worker = WorkerRuntime(container, concurrency=1)
            job_res = await worker._execute_job(
                job_id=exec_job_id,
                job_type="backlink_execute_action",
                payload={"action_id": gh_action_id},
            )
            assert job_res["status"] == BacklinkActionStatus.SUBMITTED.value
            assert job_res["result_url"] == "https://github.com/sindresorhus/awesome-tools/pull/42"

        # Verify direct link_verify worker job with backlink_action_id (prospect_id=None)
        async with container.uow_factory() as uow:
            prs, _ = await uow.prs.list_filtered(source="github_awesome")
            assert len(prs) == 1
            assert prs[0]["pr_number"] == 42

        with patch.object(
            container.discovery._http,
            "get",
            return_value=type(
                "_Resp",
                (),
                {
                    "status_code": 200,
                    "url": "https://github.com/sindresorhus/awesome-tools/pull/42",
                    "text": '<a href="https://toolbox24.org">Toolbox24</a>',
                },
            )(),
        ):
            verify_res = await worker._execute_job(
                job_id=999,
                job_type="link_verify",
                payload={"backlink_action_id": gh_action_id, "checkpoint_day": 3, "force": True},
            )
        assert verify_res["status"] == BacklinkActionStatus.VERIFIED_LIVE.value
        assert verify_res["rel_attribute"] == "dofollow"

        stats_resp = await client.get("/api/v1/backlinks/stats", headers=dash_headers)
        assert stats_resp.status_code == 200
        assert stats_resp.json()["totals"]["verified_live"] == 1
        assert stats_resp.json()["totals"]["dofollow"] == 1


async def test_backlinks_profile_making_automation_retry_and_free_browse(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    from oas.infra.browser_use_adapter import BrowserActionResult

    migrated_settings.browser_use_enabled = True
    migrated_settings.browser_use_driver = "auto"
    migrated_settings.browser_use_daily_limit = 0
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.brand_kit_assets_dir = tmp_path / "brand_assets"
    migrated_settings.brand_kit_seed_path = tmp_path / "brand_kit.json"

    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert login_resp.status_code == 200
        dash_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

        # Configure free unlimited browser-use mode via RuntimeConfig API
        cfg_resp = await client.patch(
            "/api/v1/config",
            headers=dash_headers,
            json={
                "browser_use_enabled": True,
                "browser_use_driver": "auto",
                "browser_use_daily_limit": 0,
            },
        )
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["browser_use_daily_limit"] == 0
        assert cfg_resp.json()["browser_use_driver"] == "auto"

        # All 11 funnels are implemented and expose unlimited browser quota state
        stats_resp = await client.get("/api/v1/backlinks/stats", headers=dash_headers)
        assert stats_resp.status_code == 200
        funnels = stats_resp.json()["funnels"]
        assert len(funnels) == 11
        assert all(f["implemented"] is True for f in funnels)
        assert any(f["funnel"] == "brand_profile" for f in funnels)
        assert stats_resp.json()["browser_quota"]["unlimited"] is True

        # Brand Kit supports founder bio / handle / socials for profile making
        upd_kit = await client.put(
            "/api/v1/backlinks/brand-kit",
            headers=dash_headers,
            json={"handle": "toolbox24org", "pricing_model": "Free", "location": "Remote"},
        )
        assert upd_kit.status_code == 200
        assert upd_kit.json()["handle"] == "toolbox24org"

        async def _fake_resolve(host: str, _port: int) -> str:
            return "93.184.216.34"

        async def _fake_search(
            *_args: object, **_kwargs: object
        ) -> list[SearchResult]:
            return [
                SearchResult(
                    rank=1,
                    title="Cool Tool Directory",
                    url="https://alternativeto.net/software/new/",
                    snippet="Submit software",
                    provider="mock",
                )
            ]

        with (
            patch("oas.services.backlink_funnel_service.resolve_and_validate_host", side_effect=_fake_resolve),
            patch.object(container.backlinks._search, "search", side_effect=_fake_search),
        ):
            prof_disc = await client.post(
                "/api/v1/backlinks/discover",
                headers=dash_headers,
                json={"funnel": BacklinkFunnel.BRAND_PROFILE.value, "seed_topic": "utilities", "limit": 3},
            )
            assert prof_disc.status_code == 200
            assert prof_disc.json()["created"] == 3
            assert all(a["action_type"] == BacklinkActionType.PROFILE_CREATE.value for a in prof_disc.json()["actions"])

            # Tool-specific directory submission deduplicates cleanly per tool_slug
            tool_disc_1 = await client.post(
                "/api/v1/backlinks/discover",
                headers=dash_headers,
                json={
                    "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    "seed_topic": "avif converter",
                    "tool_slug": "avif-to-png",
                    "limit": 2,
                },
            )
            assert tool_disc_1.status_code == 200
            assert tool_disc_1.json()["created"] >= 1
            first_action = tool_disc_1.json()["actions"][0]
            assert first_action["canonical_url_key"].endswith("#tool=avif-to-png")

        # Create a failed directory action mimicking legacy OAS_BROWSER_USE_ENABLED=false failure, then retry
        with patch("oas.services.backlink_funnel_service.resolve_and_validate_host", side_effect=_fake_resolve):
            prep = await client.post(
                "/api/v1/backlinks/actions",
                headers=agent_headers,
                json={
                    "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    "action_type": BacklinkActionType.DIRECTORY_SUBMIT.value,
                    "target_url": "https://toolify.ai/submit",
                },
            )
        assert prep.status_code == 200
        failed_id = int(prep.json()["action"]["id"])
        async with container.uow_factory() as uow:
            await uow.backlinks.update_fields(
                failed_id,
                status=BacklinkActionStatus.FAILED.value,
                needs_human_reason="OAS_BROWSER_USE_ENABLED is false",
                approved_by="owner:dash",
            )

        fake_run = BrowserActionResult(
            available=True,
            success=True,
            submitted=True,
            needs_human_action=False,
            extracted_url="https://toolify.ai/tools/toolbox24",
            detected_fields=["url", "description"],
            requires_reciprocal_link=False,
            summary="Submitted via free Playwright runner",
            steps_taken=3,
            cost_usd=0.0,
        )
        with (
            patch("oas.services.backlink_funnel_service.resolve_and_validate_host", side_effect=_fake_resolve),
            patch.object(container.backlinks._browser_use, "is_available", return_value=True),
            patch.object(container.backlinks._browser_use, "run_task", return_value=fake_run),
            patch.object(
                container.backlinks._browser_use,
                "discover_with_browser",
                return_value={"available": True, "items": [], "count": 0, "summary": "ok"},
            ),
        ):
            retry_resp = await client.post(
                "/api/v1/backlinks/retry-failed",
                headers=dash_headers,
                json={"action_ids": [failed_id], "execute_now": True},
            )
            assert retry_resp.status_code == 200
            assert retry_resp.json()["retried_count"] == 1
            assert retry_resp.json()["executed_count"] == 1
            assert retry_resp.json()["errors"] == []

            refreshed = await client.get(f"/api/v1/backlinks/actions/{failed_id}", headers=dash_headers)
            assert refreshed.status_code == 200
            assert refreshed.json()["status"] == BacklinkActionStatus.SUBMITTED.value
            assert refreshed.json()["result_url"] == "https://toolify.ai/tools/toolbox24"

            # Free browse endpoint works without paid API keys
            browse_resp = await client.post(
                "/api/v1/backlinks/browse",
                headers=dash_headers,
                json={"target_url": "https://toolify.ai/submit"},
            )
            assert browse_resp.status_code == 200
            assert browse_resp.json()["success"] is True

            # Automation cycle runs cleanly across funnels (including syndication_reclaim GSC lookup)
            auto_resp = await client.post(
                "/api/v1/backlinks/automate",
                headers=dash_headers,
                json={
                    "funnels": [
                        BacklinkFunnel.BRAND_PROFILE.value,
                        BacklinkFunnel.SYNDICATION_RECLAIM.value,
                    ],
                    "seed_topic": "converters",
                    "limit_per_funnel": 2,
                    "preview_new": True,
                },
            )
            assert auto_resp.status_code == 200
            assert auto_resp.json()["funnels"] == [
                BacklinkFunnel.BRAND_PROFILE.value,
                BacklinkFunnel.SYNDICATION_RECLAIM.value,
            ]

            # Agent key cannot approve inside /automate (RBAC requires outreach:approve)
            denied = await client.post(
                "/api/v1/backlinks/automate",
                headers=agent_headers,
                json={"funnels": [BacklinkFunnel.BRAND_PROFILE.value]},
            )
            assert denied.status_code == 403

            # Actionable payload v2 creation + PATCH /actions/{id}/payload editing + sanitization
            with patch(
                "oas.services.backlink_funnel_service.resolve_and_validate_host",
                side_effect=_fake_resolve,
            ):
                v2_prep = await client.post(
                    "/api/v1/backlinks/actions",
                    headers=agent_headers,
                    json={
                        "funnel": BacklinkFunnel.BRAND_PROFILE.value,
                        "action_type": BacklinkActionType.PROFILE_CREATE.value,
                        "target_url": "https://www.linkedin.com/feed/",
                        "tool_slug": "oas-backlink-funnels",
                        "site_type": "social_post",
                        "post_content": {
                            "platform": "linkedin",
                            "title": "Zero-Signup Utilities",
                            "body_markdown": "Built 118k+ client-side utilities at Toolbox24.",
                            "cta_url": "https://toolbox24.org",
                            "hashtags": ["#WebDev", "#DevTools"],
                        },
                        "payload": {"tool_slug": "oas-backlink-funnels"},
                    },
                )
            assert v2_prep.status_code == 200
            v2_action = v2_prep.json()["action"]
            v2_id = int(v2_action["id"])
            v2_payload = v2_action["payload"]
            assert v2_payload["schema_version"] == 2
            assert v2_payload["site_type"] == "social_post"
            assert v2_payload["target_asset"]["target_url"] == "https://toolbox24.org"
            assert v2_payload["target_asset"]["tool_slug"] is None
            assert (
                v2_payload["content"]["post_content"]["body_markdown"]
                == "Built 118k+ client-side utilities at Toolbox24."
            )

            # Agent cannot call dashboard-scoped payload editor
            agent_patch_denied = await client.patch(
                f"/api/v1/backlinks/actions/{v2_id}/payload",
                headers=agent_headers,
                json={"payload": v2_payload},
            )
            assert agent_patch_denied.status_code == 403

            # Owner updates copy via PATCH /actions/{id}/payload
            updated_raw_payload = dict(v2_payload)
            updated_raw_payload["content"] = {
                **dict(v2_payload["content"]),
                "post_content": {
                    **dict(v2_payload["content"]["post_content"]),
                    "body_markdown": "Updated privacy-first copy for LinkedIn.",
                },
            }
            patch_resp = await client.patch(
                f"/api/v1/backlinks/actions/{v2_id}/payload",
                headers=dash_headers,
                json={"payload": updated_raw_payload},
            )
            assert patch_resp.status_code == 200
            assert (
                patch_resp.json()["payload"]["content"]["post_content"]["body_markdown"]
                == "Updated privacy-first copy for LinkedIn."
            )

            # Create a legacy flat v1 PyPI action and simulate prior run state + domain session
            async with container.uow_factory() as uow:
                legacy_row, _ = await uow.backlinks.create_or_get(
                    funnel=BacklinkFunnel.DEV_MARKETPLACE.value,
                    action_type=BacklinkActionType.PROFILE_CREATE.value,
                    target_url="https://pypi.org/account/register/",
                    canonical_url_key="pypi.org/account/register",
                    target_domain="pypi.org",
                    status=BacklinkActionStatus.SUBMITTED.value,
                    payload={
                        "registry_name": "PyPI Package Index",
                        "site_url": "https://toolbox24.org/oas-backlink-funnels",
                        "tool_slug": "oas-backlink-funnels",
                        "tagline": "OLD STALE TAGLINE",
                    },
                )
                legacy_id = int(legacy_row["id"])
                await uow.backlinks.update_fields(
                    legacy_id,
                    result_url="https://pypi.org/user/stale/",
                    rel_attribute="nofollow",
                    needs_human_reason="timeout",
                )
                await uow.backlink_sessions.upsert_session(
                    target_domain="pypi.org",
                    logged_in_confirmed=True,
                )

            # Bulk refresh persists v2 schema directly into SQLite (and fixes pypi start_url + slug)
            bulk_ref_resp = await client.post(
                "/api/v1/backlinks/actions/refresh-payloads",
                headers=dash_headers,
                json={"only_legacy_v1": True},
            )
            assert bulk_ref_resp.status_code == 200
            assert bulk_ref_resp.json()["updated_count"] >= 1
            assert legacy_id in bulk_ref_resp.json()["updated_ids"]

            async with container.uow_factory() as uow:
                raw_db = await uow.backlinks.get_by_id(legacy_id)
                assert raw_db is not None
                assert raw_db["payload"]["schema_version"] == 2
                assert raw_db["payload"]["entry_urls"]["start_url"] == "https://pypi.org/manage/account/"
                assert raw_db["payload"]["target_asset"]["target_url"] == "https://toolbox24.org"

            # Per-action regenerate wipes stale copy & generates clean v2 payload from BrandKit
            regen_resp = await client.post(
                f"/api/v1/backlinks/actions/{legacy_id}/refresh-payload",
                headers=dash_headers,
                json={"regenerate": True},
            )
            assert regen_resp.status_code == 200
            assert regen_resp.json()["payload"]["content"]["tagline"] != "OLD STALE TAGLINE"
            assert regen_resp.json()["payload"]["milestones"] == []

            # Start over resets submitted/failed/needs_human action back to pending_approval & clears session
            agent_reset_denied = await client.post(
                f"/api/v1/backlinks/actions/{legacy_id}/start-over",
                headers=agent_headers,
                json={"target_status": "approved", "regenerate_payload": True},
            )
            assert agent_reset_denied.status_code == 403

            reset_resp = await client.post(
                f"/api/v1/backlinks/actions/{legacy_id}/start-over",
                headers=dash_headers,
                json={
                    "target_status": "pending_approval",
                    "regenerate_payload": True,
                    "clear_domain_session": True,
                },
            )
            assert reset_resp.status_code == 200
            reset_body = reset_resp.json()
            assert reset_body["previous_status"] == BacklinkActionStatus.SUBMITTED.value
            assert reset_body["target_status"] == BacklinkActionStatus.PENDING_APPROVAL.value
            assert reset_body["cleared_domain_session"] is True
            reset_act = reset_body["action"]
            assert reset_act["status"] == BacklinkActionStatus.PENDING_APPROVAL.value
            assert reset_act["result_url"] is None
            assert reset_act["rel_attribute"] is None
            assert reset_act["needs_human_reason"] is None
            assert reset_act["payload"]["schema_version"] == 2
            assert reset_act["payload"]["milestones"] == []

            async with container.uow_factory() as uow:
                assert await uow.backlink_sessions.get_latest_for_domain("pypi.org") is None
