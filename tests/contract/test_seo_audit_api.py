"""Contract tests for /api/v1/seo-audits REST endpoints and RBAC."""

from __future__ import annotations

import httpx
import pytest
import respx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.transport.api.app import create_app


async def test_seo_audits_rest_endpoints_and_rbac(
    container: ServiceContainer,
    migrated_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    container.seo_auditor._http._skip_dns_pinning = True  # noqa: SLF001
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        assert (await client.get("/api/v1/seo-audits", headers=agent_headers)).status_code == 403
        assert (
            await client.post(
                "/api/v1/seo-audits/run",
                headers=agent_headers,
                json={"url": "https://toolbox24.org/torque-converter"},
            )
        ).status_code == 403

        html = """
        <html>
          <head>
            <title>Pressure Converter - Online PSI/Bar Calculator</title>
            <meta name="description" content="Convert PSI, Bar, and Pascal pressure values instantly with ISO precision formulas." />
            <link rel="canonical" href="https://toolbox24.org/pressure-converter" />
          </head>
          <body><h1>Pressure Converter</h1><p>1 bar = 100000 Pa.</p></body>
        </html>
        """
        with respx.mock(assert_all_called=True) as router:
            router.get("https://toolbox24.org/pressure-converter").mock(
                return_value=httpx.Response(200, text=html)
            )
            router.get("https://toolbox24.org/robots.txt").mock(
                return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
            )
            router.get("https://toolbox24.org/llms.txt").mock(
                return_value=httpx.Response(200, text="# ToolBox24\n")
            )

            run_resp = await client.post(
                "/api/v1/seo-audits/run",
                headers=dash_headers,
                json={"url": "https://toolbox24.org/pressure-converter"},
            )
        assert run_resp.status_code == 200
        audit_id = int(run_resp.json()["audit"]["id"])

        list_resp = await client.get("/api/v1/seo-audits", headers=dash_headers)
        assert list_resp.status_code == 200
        body = list_resp.json()
        assert body["summary"]["total_audits"] == 1
        assert body["items"][0]["id"] == audit_id

        detail_resp = await client.get(f"/api/v1/seo-audits/{audit_id}", headers=dash_headers)
        assert detail_resp.status_code == 200
        assert "geo_breakdown" in detail_resp.json()

        # Without OAS_REPO_PATH, calling propose-pr with create_root_ai_files=False returns synthesized SQL/JSON preview & proposals
        pr_resp = await client.post(
            f"/api/v1/seo-audits/{audit_id}/propose-pr",
            headers=dash_headers,
            json={"create_root_ai_files": False, "dry_run": True},
        )
        assert pr_resp.status_code == 200
        assert isinstance(pr_resp.json()["remediation_proposals"], list)

        # Tier C REST endpoints: PR Lift & Readiness telemetry
        lift_resp = await client.get("/api/v1/analytics/pr-lift", headers=dash_headers)
        assert lift_resp.status_code == 200
        assert lift_resp.json()["items"] == []

        eval_lift_resp = await client.post("/api/v1/analytics/pr-lift/evaluate", headers=dash_headers)
        assert eval_lift_resp.status_code == 200

        ready_resp = await client.get("/health/ready")
        assert ready_resp.status_code == 200
        comps = ready_resp.json()["components"]
        assert "playwright_spa" in comps
        assert "pagespeed_v5" in comps
