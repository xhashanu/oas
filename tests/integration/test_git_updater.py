"""Integration tests for GitUpdaterAdapter worktrees, diff dry-run, PR creation, validators, and path containment."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import respx

from oas.domain.errors import ValidationError
from oas.infra.site_adapters.git_updater import (
    GitUpdaterAdapter,
    PatchPlan,
    ReplaceFileSectionOp,
    UpdateJsonMetaOp,
)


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


async def _setup_temp_git_repo(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    bare.mkdir()
    await _git(bare, "init", "--bare", "-b", "main")

    repo = tmp_path / "site-repo"
    repo.mkdir()
    await _git(repo, "init", "-b", "main")
    await _git(repo, "config", "user.email", "ci@toolbox24.org")
    await _git(repo, "config", "user.name", "OAS CI")
    await _git(repo, "remote", "add", "origin", str(bare))

    meta_file = repo / "tools.json"
    meta_file.write_text(json.dumps({"title": "Toolbox24", "version": 1}, indent=2) + "\n", encoding="utf-8")
    page_file = repo / "index.html"
    page_file.write_text("<html><body><h1>Old Heading</h1></body></html>\n", encoding="utf-8")

    await _git(repo, "add", ".")
    await _git(repo, "commit", "-m", "Initial commit")
    await _git(repo, "push", "-u", "origin", "main")
    return bare, repo


async def test_git_updater_dry_run_pr_validation_and_traversal(tmp_path: Path) -> None:
    bare, repo = await _setup_temp_git_repo(tmp_path)
    adapter = GitUpdaterAdapter(
        repo_path=repo,
        github_repo="xhashanu/toolbox24-test",
        github_token="ghp_test_token_12345",
    )

    # 1) Dry run produces unified diff without leaving worktree/branch behind or mutating main
    dry_plan = PatchPlan(
        title="chore: update tool metadata",
        description="Bump metadata version cleanly",
        branch_name="oas/update-meta-1",
        affected_urls=["https://toolbox24.org/"],
        operations=[
            UpdateJsonMetaOp(relative_path="tools.json", updates={"version": 2, "seo": "ok"}),
            ReplaceFileSectionOp(
                relative_path="index.html",
                target="<h1>Old Heading</h1>",
                replacement="<h1>Fast Free Tools</h1>",
            ),
        ],
    )
    dry_res = await adapter.execute_plan(dry_plan, dry_run=True)
    assert dry_res["success"] is True
    assert dry_res["dry_run"] is True
    assert '"version": 2' in dry_res["diff"]
    assert "Fast Free Tools" in dry_res["diff"]
    assert json.loads((repo / "tools.json").read_text(encoding="utf-8"))["version"] == 1
    assert await _git(repo, "worktree", "list", "--porcelain") != ""
    assert "oas/update-meta-1" not in await _git(repo, "branch", "--list")

    # 2) Live run pushes branch to origin and opens draft GitHub PR
    live_plan = PatchPlan(
        title="feat: add fast free tools heading",
        description="Update hero heading and metadata",
        branch_name="oas/update-meta-2",
        affected_urls=["https://toolbox24.org/"],
        operations=[
            UpdateJsonMetaOp(relative_path="tools.json", updates={"version": 3}),
        ],
    )
    with respx.mock(assert_all_called=True) as router:
        router.post("https://api.github.com/repos/xhashanu/toolbox24-test/pulls").mock(
            return_value=httpx.Response(
                201, json={"html_url": "https://github.com/xhashanu/toolbox24-test/pull/42"}
            )
        )
        live_res = await adapter.execute_plan(live_plan, dry_run=False, draft_pr=True)

    assert live_res["success"] is True
    assert live_res["dry_run"] is False
    assert live_res["pr_url"] == "https://github.com/xhashanu/toolbox24-test/pull/42"
    remote_branches = await _git(bare, "branch")
    assert "oas/update-meta-2" in remote_branches

    # 3) HTML validator rejects unclosed <html> tag and still removes temp worktree + branch
    bad_html_plan = PatchPlan(
        title="broken html",
        description="Should fail HTML validation",
        branch_name="oas/broken-html",
        operations=[
            ReplaceFileSectionOp(
                relative_path="index.html",
                target="</html>",
                replacement="",
            )
        ],
    )
    with pytest.raises(ValidationError, match="unclosed <html>"):
        await adapter.execute_plan(bad_html_plan, dry_run=True)
    assert "oas/broken-html" not in await _git(repo, "branch", "--list")

    # 4) Path traversal outside repo must be blocked
    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("SECRET_CONTENT", encoding="utf-8")
    traversal_plan = PatchPlan(
        title="traversal attempt",
        description="Attempt escaping worktree",
        branch_name="oas/path-escape",
        operations=[
            ReplaceFileSectionOp(
                relative_path="../secret.txt",
                target="SECRET_CONTENT",
                replacement="PWNED",
            )
        ],
    )
    with pytest.raises(ValidationError, match="Path traversal blocked"):
        await adapter.execute_plan(traversal_plan, dry_run=True)
    assert outside_file.read_text(encoding="utf-8") == "SECRET_CONTENT"
