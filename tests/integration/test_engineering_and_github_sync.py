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
