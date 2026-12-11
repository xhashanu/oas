"""Unit tests for SystemUpdateService git safety, history parsing, and pull_main_branch."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from oas.domain.errors import ConflictError
from oas.services.system_update_service import SystemUpdateService


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _make_uow_factory(alembic_rev: str | None = "0016_test") -> MagicMock:
    session = MagicMock()
    res = MagicMock()
    res.first.return_value = (alembic_rev,) if alembic_rev else None
    session.execute = AsyncMock(return_value=res)

    audit = MagicMock()
    audit.record = AsyncMock()

    uow = MagicMock()
    uow.session = session
    uow.audit = audit

    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=uow)
    ctx.__aexit__ = AsyncMock(return_value=None)
    return MagicMock(return_value=ctx)


async def test_missing_git_degrades_gracefully_and_parses_defensive_history(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "no_git_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text('[project]\nversion = "2.1.0"\n', encoding="utf-8")
    state_dir = repo_root / "data" / "deploy"
    state_dir.mkdir(parents=True)
    (state_dir / "release_history.jsonl").write_text(
        '{"event":"deployed","tag":"prod-1","commit_sha":"abc1234","timestamp_utc":"2026-12-01T00:00:00Z"}\n'
        "not-valid-json\n"
        "\n",
        encoding="utf-8",
    )

    svc = SystemUpdateService(
        uow_factory=_make_uow_factory("0016_site_auth"),
        repo_root=repo_root,
        state_dir=state_dir,
    )
    status = await svc.get_update_status()
    assert status["git_available"] is False
    assert status["app_version"] == "2.1.0"
    assert status["alembic_revision"] == "0016_site_auth"
    assert len(status["release_history"]) == 1
    assert status["release_history"][0]["tag"] == "prod-1"
    assert len(status["timeline"]) == 1


async def test_pull_main_rejects_non_main_branch_and_dirty_tree(tmp_path: Path) -> None:
    remote = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(remote))

    work = tmp_path / "work"
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Tester")
    _git(work, "checkout", "-b", "main")
    (work / "README.md").write_text("init\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "initial commit")
    _git(work, "push", "-u", "origin", "main")

    svc = SystemUpdateService(uow_factory=_make_uow_factory(), repo_root=work)

    # Non-main branch is rejected
    _git(work, "checkout", "-b", "feat/other")
    with pytest.raises(ConflictError, match="feat/other"):
        await svc.pull_main_branch(
            actor_id="owner", actor_scope="admin:*", correlation_id="c1"
        )

    # Dirty tracked file on main is rejected
    _git(work, "checkout", "main")
    (work / "README.md").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(ConflictError, match="uncommitted"):
        await svc.pull_main_branch(
            actor_id="owner", actor_scope="admin:*", correlation_id="c2"
        )


async def test_pull_main_from_detached_head_fast_forwards_and_avoids_duplicate_history(
    tmp_path: Path,
) -> None:
    remote = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(remote))

    seed = tmp_path / "seed"
    _git(tmp_path, "clone", str(remote), str(seed))
    _git(seed, "config", "user.email", "test@example.com")
    _git(seed, "config", "user.name", "Tester")
    _git(seed, "checkout", "-b", "main")
    (seed / "app.py").write_text("v1\n", encoding="utf-8")
    _git(seed, "add", "app.py")
    _git(seed, "commit", "-m", "v1")
    v1_sha = _git(seed, "rev-parse", "HEAD")
    _git(seed, "push", "-u", "origin", "main")

    # Server checkout starts at v1 in detached HEAD (like server-deploy.sh)
    server = tmp_path / "server"
    _git(tmp_path, "clone", str(remote), str(server))
    _git(server, "checkout", "--detach", v1_sha)

    state_dir = server / "data" / "deploy"
    state_dir.mkdir(parents=True)
    (state_dir / "current_release.json").write_text(
        json.dumps({"tag": "prod-v1", "commit_sha": v1_sha}),
        encoding="utf-8",
    )

    # Push v2 (touching frontend/) from seed
    (seed / "frontend").mkdir()
    (seed / "frontend" / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
    _git(seed, "add", "frontend/index.ts")
    _git(seed, "commit", "-m", "feat: frontend v2")
    v2_sha = _git(seed, "rev-parse", "HEAD")
    _git(seed, "push", "origin", "main")

    uow_factory = _make_uow_factory("0016_site_auth")
    svc = SystemUpdateService(uow_factory=uow_factory, repo_root=server, state_dir=state_dir)

    res = await svc.pull_main_branch(
        actor_id="owner", actor_scope="admin:*", correlation_id="c3"
    )
    assert res["already_up_to_date"] is False
    assert res["previous_sha"] == v1_sha
    assert res["new_sha"] == v2_sha
    assert res["commits_pulled"] == 1
    assert res["frontend_changed"] is True
    assert res["restart_recommended"] is True
    assert res["vps_finish_command"] == "bash deploy/server-deploy.sh --force"
    assert res["status"]["branch"] == "main"
    assert res["status"]["detached"] is False
    assert res["status"]["release_matches_head"] is False

    # Second pull should report already_up_to_date without duplicating release_history.jsonl
    res2 = await svc.pull_main_branch(
        actor_id="owner", actor_scope="admin:*", correlation_id="c4"
    )
    assert res2["already_up_to_date"] is True
    hist_lines = (state_dir / "release_history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(hist_lines) == 1
