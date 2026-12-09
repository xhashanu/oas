"""Integration tests for SeoAuditService, 24h SyncGuard cooldown, BugReport creation, Auto-PR & Worker."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr
from sqlalchemy import text

from oas.config import Settings
from oas.container import build_container
from oas.domain.enums import BugSource
from oas.domain.errors import PolicyDeniedError


async def _git(cwd: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {stderr.decode(errors='replace')}")
    return stdout.decode(errors="replace").strip()


async def _setup_git_repo(tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    bare.mkdir()
    await _git(bare, "init", "--bare", "-b", "main")

    repo = tmp_path / "site-repo"
    repo.mkdir()
    await _git(repo, "init", "-b", "main")
    await _git(repo, "config", "user.email", "ci@toolbox24.org")
    await _git(repo, "config", "user.name", "OAS CI")
    await _git(repo, "remote", "add", "origin", str(bare))
    (repo / "index.php").write_text("<?php echo 'Toolbox24';\n", encoding="utf-8")
    await _git(repo, "add", ".")
    await _git(repo, "commit", "-m", "Initial commit")
    await _git(repo, "push", "-u", "origin", "main")
    return repo


async def test_seo_audit_lifecycle_cooldown_bug_filing_and_auto_pr(
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    repo = await _setup_git_repo(tmp_path)
    cfg = migrated_settings.model_copy(
        update={
            "repo_path": repo,
            "github_repo": "xhashanu/toolbox24-test",
            "github_token": SecretStr("ghp_test_token_seo_123"),
            "site_public_dir": "public",
        }
    )
    c = build_container(cfg)
    c.seo_auditor._http._skip_dns_pinning = True  # noqa: SLF001
    try:
        html = """
        <html lang="en">
          <head><title>Short</title></head>
          <body><h1>Torque Converter</h1><p>Minimal text</p></body>
        </html>
        """
        with respx.mock(assert_all_called=True) as router:
            router.get("https://toolbox24.org/torque-converter").mock(
                return_value=httpx.Response(200, text=html)
            )
            router.get("https://toolbox24.org/robots.txt").mock(
                return_value=httpx.Response(404)
            )
            router.get("https://toolbox24.org/llms.txt").mock(
                return_value=httpx.Response(404)
            )

            first = await c.seo_audits.audit_single_url(
                "https://toolbox24.org/torque-converter",
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-seo-1",
            )
        audit_id = int(first["id"])
        assert first["issues_count_high"] >= 2
        assert first["geo_breakdown"]["llms_txt_present"] is False

        # BugReport(source='seo_audit') created cleanly once
        async with c.uow_factory() as uow:
            bugs, _ = await uow.bugs.list_filtered(source=BugSource.SEO_AUDIT.value)
        assert len(bugs) == 1
        assert bugs[0]["affected_url"] == "https://toolbox24.org/torque-converter"

        # 24h SyncGuard cooldown returns cached result with 0 upstream HTTP requests
        cached = await c.seo_audits.audit_single_url(
            "https://toolbox24.org/torque-converter",
            actor_id="agent:hermes",
            actor_scope="agent:mcp",
            correlation_id="corr-seo-2",
        )
        assert cached["cached"] is True
        assert cached["id"] == audit_id

        # Non-owner scope cannot force-bypass 24h cooldown
        with pytest.raises(PolicyDeniedError) as exc_info:
            await c.seo_audits.audit_single_url(
                "https://toolbox24.org/torque-converter",
                force=True,
                actor_id="agent:hermes",
                actor_scope="agent:mcp",
                correlation_id="corr-seo-3",
            )
        assert exc_info.value.code == "FORCE_SYNC_OWNER_ONLY"

        # Dry-run PR synthesizes public/robots.txt & public/llms.txt + structured DB remediation proposals
        dry = await c.seo_audits.generate_fix_pr(
            audit_id,
            dry_run=True,
            actor_id="owner:dash",
            actor_scope="dashboard:write",
            correlation_id="corr-pr-dry",
        )
        assert dry["dry_run"] is True
        diff = dry["patch_result"]["diff"]
        assert "public/robots.txt" in diff
        assert "public/llms.txt" in diff
        assert len(dry["remediation_proposals"]) >= 1

        # Live PR pushes branch to origin and links CodebasePr -> SeoAudit.linked_pr_id
        with respx.mock(assert_all_called=True) as router:
            router.post("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                return_value=httpx.Response(
                    201,
                    json={"html_url": "https://github.com/xhashanu/toolbox24-test/pull/77"},
                )
            )
            live = await c.seo_audits.generate_fix_pr(
                audit_id,
                dry_run=False,
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-pr-live",
            )
        assert live["dry_run"] is False
        assert live["patch_result"]["pr_url"] == "https://github.com/xhashanu/toolbox24-test/pull/77"

        detail = await c.seo_audits.get_audit_detail(audit_id)
        assert detail["linked_pr_id"] is not None

        # Worker seo_audit_batch execution sanity check via direct call
        batch = await c.seo_audits.run_batch(
            urls=["https://toolbox24.org/torque-converter"],
            actor_id="worker:test",
            actor_scope="worker",
            correlation_id="corr-batch",
        )
        assert batch["audited_count"] == 1
        assert batch["cached_count"] == 1

        async with c.session_factory() as s:
            count = (await s.execute(text("SELECT COUNT(*) FROM seo_audits"))).scalar_one()
            assert count == 1
    finally:
        await c.close()


async def test_sitemap_parity_audit_generate_fix_pr_avoids_unsafe_slug_error(
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduces Screenshot 1: sitemap_parity audit on /sitemap.xml must generate clean remediation PRs without treating 'sitemap.xml' as a tool_slug."""
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    repo = await _setup_git_repo(tmp_path)
    cfg = migrated_settings.model_copy(
        update={
            "repo_path": repo,
            "github_repo": "xhashanu/toolbox24-test",
            "github_token": SecretStr("ghp_test_token_seo_123"),
            "site_public_dir": "public",
        }
    )
    c = build_container(cfg)
    c.seo_auditor._http._skip_dns_pinning = True  # noqa: SLF001
    try:
        sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://toolbox24.org/avif-to-bmp</loc></url>
        </urlset>"""
        with respx.mock(assert_all_called=True) as router:
            router.get("https://toolbox24.org/sitemap.xml").mock(
                return_value=httpx.Response(200, text=sitemap_xml)
            )
            router.get("https://toolbox24.org/avif-to-bmp").mock(
                return_value=httpx.Response(410, text="Gone")
            )
            audit = await c.seo_audits.audit_sitemap_parity(
                origin="https://toolbox24.org",
                probe_limit=10,
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-sitemap-pr-1",
            )

        audit_id = int(audit["id"])
        assert audit["audit_type"] == "sitemap_parity"
        assert audit["page_url"] == "https://toolbox24.org/sitemap.xml"

        dry = await c.seo_audits.generate_fix_pr(
            audit_id,
            dry_run=True,
            actor_id="owner:dash",
            actor_scope="dashboard:write",
            correlation_id="corr-sitemap-pr-2",
        )
        assert dry["dry_run"] is True
        diff = dry["patch_result"]["diff"]
        assert "sitemap.xml" not in dry.get("remediation_proposals", [{}])[0].get("table", "")
        assert "avif-to-bmp" in diff
        assert "public/llms.txt" not in diff
        assert any(
            p.get("rule_id") == "TECH_SITEMAP_ERROR_URL"
            for p in dry["remediation_proposals"]
        )
    finally:
        await c.close()
