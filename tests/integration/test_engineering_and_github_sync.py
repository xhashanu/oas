"""Integration tests for GitHub Issues/PRs sync, bug-to-goal linking, and UpdaterService PR tracking."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import build_container
from oas.db.models import SeoAudit, SeoAuditIssue
from oas.infra.site_adapters.git_updater import PatchPlan, UpdateJsonMetaOp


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


async def _setup_temp_git_repo(tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    bare.mkdir()
    await _git(bare, "init", "--bare", "-b", "main")
    repo = tmp_path / "site-repo"
    repo.mkdir()
    await _git(repo, "init", "-b", "main")
    await _git(repo, "config", "user.email", "ci@toolbox24.org")
    await _git(repo, "config", "user.name", "OAS CI")
    await _git(repo, "remote", "add", "origin", str(bare))
    (repo / "tools.json").write_text(json.dumps({"title": "Toolbox24", "version": 1}) + "\n", encoding="utf-8")
    await _git(repo, "add", ".")
    await _git(repo, "commit", "-m", "init")
    await _git(repo, "push", "-u", "origin", "main")
    return repo


async def test_github_sync_state_all_updater_pr_tracking_and_bug_resolution(
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    repo = await _setup_temp_git_repo(tmp_path)
    cfg = migrated_settings.model_copy(
        update={
            "repo_path": repo,
            "github_repo": "xhashanu/toolbox24-test",
            "github_token": SecretStr("ghp_test_sync_token"),
        }
    )
    c = build_container(cfg)
    try:
        # 1) Create manual bug, push to GitHub Issue, and link to a Weekly Goal
        bug = await c.engineering.create_bug(
            title="Fix broken canonical tag on UUID generator",
            description="Canonical points to http instead of https.",
            affected_url="https://toolbox24.org/uuid-generator",
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="eng-1",
        )
        bug_id = int(bug["id"])

        with respx.mock(assert_all_called=True) as router:
            router.post("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                return_value=httpx.Response(
                    201,
                    json={
                        "number": 77,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/issues/77",
                    },
                )
            )
            pushed = await c.engineering.push_bug_to_github(
                bug_id,
                actor_id="owner",
                actor_scope="dashboard:write",
                correlation_id="eng-2",
            )
        assert pushed["github_issue_number"] == 77

        goal = await c.engineering.link_bug_to_goal(
            bug_id,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="eng-3",
        )
        goal_id = int(goal["id"])

        # 2) UpdaterService creates PR linked to bug_id + goal_id -> auto-creates codebase_prs row
        plan = PatchPlan(
            title="fix: canonical tag on uuid-generator",
            description="Fix canonical metadata",
            branch_name="oas/fix-canonical-77",
            affected_urls=["https://toolbox24.org/uuid-generator"],
            operations=[UpdateJsonMetaOp(relative_path="tools.json", updates={"version": 2})],
            bug_report_id=bug_id,
            goal_id=goal_id,
        )
        with respx.mock(assert_all_called=True) as router:
            router.post("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                return_value=httpx.Response(
                    201,
                    json={
                        "number": 88,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/pull/88",
                    },
                )
            )
            pr_res = await c.updater.apply_patch_plan(
                plan,
                dry_run=False,
                actor_id="mcp:hermes",
                actor_scope="agent:mcp",
                correlation_id="eng-4",
            )
        assert pr_res["pr_number"] == 88

        bugs_after_pr, _ = await c.engineering.list_bugs()
        linked_bug = next(b for b in bugs_after_pr if b["id"] == bug_id)
        assert linked_bug["status"] == "pr_opened"
        assert linked_bug["linked_pr_number"] == 88

        # 3) GitHub sync queries state=all, filters out PRs from /issues,
        # propagates PR #88 merged state, and resolves linked bug + goal!
        def _gh_issues(request: httpx.Request) -> httpx.Response:
            assert request.url.params.get("state") == "all"
            assert request.url.params.get("per_page") == "100"
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 77,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/issues/77",
                        "title": "Fix broken canonical tag on UUID generator",
                        "body": "Canonical points to http instead of https.",
                        "state": "open",
                        "labels": [{"name": "bug"}, {"name": "high"}],
                        "user": {"login": "ashanul"},
                    },
                    {
                        "number": 88,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/pull/88",
                        "title": "PR masquerading inside /issues",
                        "state": "closed",
                        "pull_request": {"url": "..."},
                    },
                    {
                        "number": 79,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/issues/79",
                        "title": "Already closed GH issue",
                        "body": "Closed upstream",
                        "state": "closed",
                        "labels": [{"name": "seo"}],
                        "user": {"login": "ashanul"},
                    },
                ],
            )

        def _gh_pulls(request: httpx.Request) -> httpx.Response:
            assert request.url.params.get("state") == "all"
            assert request.url.params.get("per_page") == "100"
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 88,
                        "title": "fix: canonical tag on uuid-generator",
                        "state": "closed",
                        "draft": False,
                        "merged_at": "2026-12-08T01:30:00Z",
                        "html_url": "https://github.com/xhashanu/toolbox24-test/pull/88",
                        "head": {"ref": "oas/fix-canonical-77"},
                    }
                ],
            )

        with respx.mock(assert_all_called=True) as router:
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                side_effect=_gh_issues
            )
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                side_effect=_gh_pulls
            )
            gh_res = await c.engineering.sync_github()

        assert gh_res["synced"] is True
        assert gh_res["issues_created"] == 1  # Issue #79 created; #88 PR filtered out; #77 updated
        assert gh_res["bugs_resolved"] == 1  # Bug #bug_id resolved when PR #88 merged

        eval_res = await c.goals.evaluate_and_rollover()
        assert eval_res["achieved"] >= 1
        goal_after = await c.goals.get_goal(goal_id)
        assert goal_after["status"] == "achieved"
    finally:
        await c.close()


async def test_push_bug_seo_audit_context_batch_autofix_and_draft_pr_linking(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "github_repo": "xhashanu/toolbox24-test",
            "github_token": SecretStr("ghp_test_sync_token"),
        }
    )
    c = build_container(cfg)
    try:
        async with c.uow_factory() as uow:
            await uow.seo_audits.create_audit_with_issues(
                SeoAudit(
                    audit_type="page",
                    page_url="https://toolbox24.org/avif-to-bmp",
                    http_status=410,
                    overall_score=42,
                    geo_score=48,
                    issues_count_critical=1,
                ),
                [
                    SeoAuditIssue(
                        category="technical",
                        rule_id="HTTP_STATUS_4XX",
                        severity="critical",
                        title="Sitemap URL returned HTTP 410 Gone",
                        evidence="GET https://toolbox24.org/avif-to-bmp -> 410 Gone",
                        recommended_fix="Align Sitemap::tools_standalone() with Router/controller gating.",
                    )
                ],
            )

        bug1 = await c.engineering.create_bug(
            title="Fix 410 Gone on standalone sitemap routes",
            description="Standalone sitemap URLs fail live HTTP probe.",
            affected_url="https://toolbox24.org/avif-to-bmp",
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="eng-ctx-1",
        )
        bug2 = await c.engineering.create_bug(
            title="Improve homepage meta description CTR",
            description="Meta description truncated under 155 chars.",
            affected_url="https://toolbox24.org/",
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="eng-ctx-2",
        )
        b1_id = int(bug1["id"])
        b2_id = int(bug2["id"])

        created_payloads: list[dict[str, object]] = []

        def _create_issue(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            created_payloads.append(payload)
            num = 100 + len(created_payloads)
            return httpx.Response(
                201,
                json={
                    "number": num,
                    "html_url": f"https://github.com/xhashanu/toolbox24-test/issues/{num}",
                },
            )

        with respx.mock(assert_all_called=True) as router:
            router.post("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                side_effect=_create_issue
            )
            batch_res = await c.engineering.push_open_bugs_to_github(
                autofix_label=True,
                actor_id="owner",
                actor_scope="dashboard:write",
                correlation_id="eng-batch-1",
            )

        assert batch_res["count"] == 2
        assert len(created_payloads) == 2
        for p in created_payloads:
            assert "antigravity-autofix" in p["labels"]  # type: ignore[operator]

        rich_payload = next(
            p for p in created_payloads if "avif-to-bmp" in str(p.get("body", ""))
        )
        rich_body = str(rich_payload["body"])
        assert "HTTP_STATUS_4XX" in rich_body
        assert "`410`" in rich_body
        assert f"OAS Bug ID: #{b1_id}" in rich_body

        # Calling trigger_bug_autofix on an already-pushed bug dispatches workflow_dispatch
        dispatched_bodies: list[dict[str, object]] = []

        def _dispatch(request: httpx.Request) -> httpx.Response:
            dispatched_bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(204)

        with respx.mock(assert_all_called=True) as router:
            router.post(
                "https://api.github.com/repos/xhashanu/toolbox24-test/actions/workflows/antigravity-autofix.yml/dispatches"
            ).mock(side_effect=_dispatch)
            trig_res = await c.engineering.trigger_bug_autofix(
                b1_id,
                actor_id="owner",
                actor_scope="dashboard:write",
                correlation_id="eng-trig-1",
            )

        assert trig_res["mode"] == "workflow_dispatch"
        assert len(dispatched_bodies) == 1
        assert dispatched_bodies[0]["ref"] == "main"
        assert "issue_number" in dispatched_bodies[0]["inputs"]  # type: ignore[operator]

        # Sync a Draft PR referencing Fixes #101 and OAS Bug ID: #<b2_id> -> bugs transition to pr_opened
        with respx.mock(assert_all_called=True) as router:
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                return_value=httpx.Response(200, json=[])
            )
            router.get("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        {
                            "number": 55,
                            "title": "fix: standalone -to- routes",
                            "state": "open",
                            "draft": True,
                            "merged_at": None,
                            "html_url": "https://github.com/xhashanu/toolbox24-test/pull/55",
                            "body": f"Fixes #{trig_res['issue_number']}\nOAS Bug ID: #{b2_id}",
                            "head": {"ref": "fix/issue-101", "sha": "abc123def"},
                        }
                    ],
                )
            )
            await c.engineering.sync_github(
                force=True,
                actor_id="owner",
                actor_scope="dashboard:write",
                correlation_id="eng-sync-draft",
            )

        async with c.uow_factory() as uow:
            b1_after = await uow.bugs.get_by_id(b1_id)
            b2_after = await uow.bugs.get_by_id(b2_id)
            assert b1_after is not None and b1_after["status"] == "pr_opened"
            assert b1_after["linked_pr_id"] is not None
            assert b2_after is not None and b2_after["status"] == "pr_opened"
            assert b2_after["linked_pr_id"] == b1_after["linked_pr_id"]
    finally:
        await c.close()
