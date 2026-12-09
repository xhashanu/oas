"""Integration tests for Tier C closed-loop: Opportunity -> Audit -> SQL/JSON PR -> Merge Baseline -> +14d/+28d Lift."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import build_container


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


async def test_tier_c_closed_loop_sql_pr_baseline_and_post_merge_lift(
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    monkeypatch.setattr("oas.infra.pagespeed_client.resolve_and_validate_host", fake_resolve)

    repo = await _setup_git_repo(tmp_path)
    cfg = migrated_settings.model_copy(
        update={
            "repo_path": repo,
            "github_repo": "xhashanu/toolbox24-test",
            "github_token": SecretStr("ghp_test_tier_c_123"),
            "site_public_dir": "public",
            "site_migrations_dir": "app/includes/migrations",
            "pagespeed_enabled": True,
        }
    )
    c = build_container(cfg)
    c.seo_auditor._http._skip_dns_pinning = True  # noqa: SLF001

    merged_dt = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
    merged_date = merged_dt.date()
    target_url = "https://toolbox24.org/torque-converter"

    try:
        # 1. Seed strict 7d pre-merge GSC baseline [merged_date - 7d .. merged_date - 1d]
        # Store with trailing slash on one day to verify URL normalization parity
        baseline_rows = []
        for offset in range(1, 8):
            d = merged_date - timedelta(days=offset)
            baseline_rows.append(
                {
                    "metric_date": d,
                    "page_url": f"{target_url}/" if offset == 1 else target_url,
                    "gsc_clicks": 10,
                    "gsc_impressions": 500,
                    "gsc_ctr": 0.02,
                    "gsc_position": 8.5,
                    "top_query": "torque converter",
                }
            )
        async with c.uow_factory() as uow:
            await uow.analytics.upsert_page_metrics_batch(
                baseline_rows, source="gsc", property_key="sc-domain:toolbox24.org"
            )
            await uow.commit()

        # 2. Run SEO audit with PSI v5 CrUX enabled
        html = """
        <html lang="en">
          <head><title>Short</title></head>
          <body><h1>Torque Converter</h1><p>Short text.</p></body>
        </html>
        """
        with respx.mock(assert_all_called=True) as router:
            router.get(target_url).mock(return_value=httpx.Response(200, text=html))
            router.get("https://toolbox24.org/robots.txt").mock(return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n"))
            router.get("https://toolbox24.org/llms.txt").mock(return_value=httpx.Response(200, text="# ToolBox24\n"))
            router.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "loadingExperience": {
                            "metrics": {
                                "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1950, "category": "FAST"},
                                "INTERACTION_TO_NEXT_PAINT": {"percentile": 120, "category": "FAST"},
                                "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5, "category": "FAST"},
                            }
                        },
                        "lighthouseResult": {"categories": {"performance": {"score": 0.96}}},
                    },
                )
            )
            audit = await c.seo_audits.audit_single_url(
                target_url,
                fetch_cwv=True,
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-tierc-1",
            )
        audit_id = int(audit["id"])
        assert audit["cwv_source"] == "crux_field"
        assert audit["cwv_lcp_ms"] == 1950.0
        assert audit["cwv_performance_score"] == 96

        # 3. Generate executable SQL + JSON PR (non-clobbering selective update) & auto-goal + lift row
        with respx.mock(assert_all_called=True) as router:
            router.post("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                return_value=httpx.Response(
                    201,
                    json={"html_url": "https://github.com/xhashanu/toolbox24-test/pull/99"},
                )
            )
            pr_res = await c.seo_audits.generate_fix_pr(
                audit_id,
                dry_run=False,
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-tierc-pr",
            )
        sql_ops = [op for op in pr_res["operations"] if str(op["relative_path"]).endswith(".sql")]
        json_ops = [op for op in pr_res["operations"] if str(op["relative_path"]).endswith(".json")]
        assert len(sql_ops) == 1
        assert len(json_ops) == 1
        assert "app/includes/migrations/seo_audit_" in sql_ops[0]["relative_path"]
        assert "ON DUPLICATE KEY UPDATE" in sql_ops[0]["content"]
        # Selective update: H1 was present in HTML, so h1_title must NOT be overwritten
        assert "`h1_title`" not in sql_ops[0]["content"]
        assert "`meta_title`" in sql_ops[0]["content"]
        assert "`meta_description`" in sql_ops[0]["content"]

        # Goal auto-created for striking-distance page & linked to PR + lift row
        assert pr_res["goal"] is not None
        assert pr_res["goal"]["goal_type"] == "codebase_pr"
        assert pr_res["pr_lift"] is not None
        assert pr_res["pr_lift"]["status"] == "pending_merge"
        assert pr_res["pr_lift"]["opportunity_type"] == "striking_distance"

        detail = await c.seo_audits.get_audit_detail(audit_id)
        artifact_issues = [i for i in detail["issues"] if i.get("remediation_artifact_path")]
        assert len(artifact_issues) >= 1

        # 4. Simulate GitHub PR merge -> captures strict 7d pre-merge baseline (70 clicks, 3500 impr, 0.02 CTR)
        with respx.mock(assert_all_called=True) as router:
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                return_value=httpx.Response(200, json=[])
            )
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {
                            "number": 99,
                            "title": "fix(seo): torque-converter",
                            "state": "closed",
                            "merged_at": merged_dt.isoformat(),
                            "html_url": "https://github.com/xhashanu/toolbox24-test/pull/99",
                            "head": {"ref": f"seo/audit-{audit_id}"},
                        }
                    ],
                )
            )
            gh_sync = await c.engineering.sync_github(
                force=True,
                actor_id="owner:dash",
                actor_scope="dashboard:write",
                correlation_id="corr-tierc-gh",
            )
        assert gh_sync["baselines_captured"] == 1

        lifts, total = await c.analytics.list_pr_lift()
        assert total == 1
        assert lifts[0]["status"] == "baseline_captured"
        assert lifts[0]["baseline_clicks"] == 70
        assert lifts[0]["baseline_ctr"] == pytest.approx(0.02, abs=1e-4)

        # 5. Seed +14d and +28d GSC windows and verify post-merge lift evaluation
        post_rows = []
        for offset in range(8, 15):
            post_rows.append(
                {
                    "metric_date": merged_date + timedelta(days=offset),
                    "page_url": target_url,
                    "gsc_clicks": 15,
                    "gsc_impressions": 500,
                    "gsc_ctr": 0.03,
                    "gsc_position": 6.0,
                }
            )
        for offset in range(22, 29):
            post_rows.append(
                {
                    "metric_date": merged_date + timedelta(days=offset),
                    "page_url": target_url,
                    "gsc_clicks": 20,
                    "gsc_impressions": 500,
                    "gsc_ctr": 0.04,
                    "gsc_position": 4.5,
                }
            )
        async with c.uow_factory() as uow:
            await uow.analytics.upsert_page_metrics_batch(
                post_rows, source="gsc", property_key="sc-domain:toolbox24.org"
            )
            await uow.commit()

        eval_res = await c.analytics.evaluate_post_merge_lift()
        assert eval_res["d14_evaluated"] == 1
        assert eval_res["d28_evaluated"] == 1

        lifts_after, _ = await c.analytics.list_pr_lift(status="completed")
        assert len(lifts_after) == 1
        row = lifts_after[0]
        assert row["d14_clicks"] == 105
        assert row["d14_click_delta"] == 35
        assert row["d14_ctr_delta"] == pytest.approx(0.01, abs=1e-4)
        assert row["d28_clicks"] == 140
        assert row["d28_click_delta"] == 70
        assert row["d28_ctr_delta"] == pytest.approx(0.02, abs=1e-4)

        # Goal auto-achieved when evaluating goals
        goal_eval = await c.goals.evaluate_and_rollover()
        assert goal_eval["achieved"] >= 1
    finally:
        await c.close()
