"""System update, release history, and git main-branch pull service."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from oas.db.uow import UoWFactory
from oas.domain.errors import ConflictError, ValidationError
from oas.observability import get_logger

logger = get_logger(__name__)

_GIT_LOG_SEP = "\x1f"
_GIT_REC_SEP = "\x1e"
_DEFAULT_TIMEOUT = 30.0
_DEFAULT_APP_VERSION = "2.0.0"


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _read_pyproject_version(repo_root: Path) -> str:
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return _DEFAULT_APP_VERSION
    try:
        raw = pyproject.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'^version\s*=\s*"([^"]+)"', raw, re.MULTILINE)
        return m.group(1) if m else _DEFAULT_APP_VERSION
    except OSError:
        return _DEFAULT_APP_VERSION


class SystemUpdateService:
    """Inspect active release/git state, timeline history, and safely pull origin/main."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        repo_root: Path | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_root = (repo_root or _default_repo_root()).resolve()
        self._state_dir = (state_dir or (self._repo_root / "data" / "deploy")).resolve()
        self._pull_lock = asyncio.Lock()

    def _git_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
        return env

    async def _run_git(
        self,
        *args: str,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(self._repo_root),
            env=self._git_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise ValidationError(f"git {' '.join(args)} timed out after {int(timeout)}s") from exc
        return (
            int(proc.returncode or 0),
            stdout_b.decode("utf-8", errors="replace").strip(),
            stderr_b.decode("utf-8", errors="replace").strip(),
        )

    async def _run_git_checked(self, *args: str, timeout: float = _DEFAULT_TIMEOUT) -> str:
        code, out, err = await self._run_git(*args, timeout=timeout)
        if code != 0:
            detail = err or out or f"exit code {code}"
            raise ValidationError(f"git {' '.join(args)} failed: {detail}")
        return out

    async def _get_alembic_revision(self) -> str | None:
        try:
            async with self._uow_factory() as uow:
                res = await uow.session.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
                row = res.first()
                return str(row[0]) if row and row[0] else None
        except Exception:
            return None

    def _read_current_release(self) -> dict[str, Any] | None:
        state_file = self._state_dir / "current_release.json"
        if not state_file.is_file():
            return None
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _read_release_history(self, limit: int = 30) -> list[dict[str, Any]]:
        history_file = self._state_dir / "release_history.jsonl"
        if not history_file.is_file():
            return []
        entries: list[dict[str, Any]] = []
        try:
            lines = history_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        for raw in lines:
            line = raw.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    entries.append(parsed)
            except json.JSONDecodeError:
                continue
        entries.reverse()
        return entries[:limit]

    def _append_release_history(self, entry: dict[str, Any]) -> None:
        self._state_dir.mkdir(parents=True, exist_ok=True)
        history_file = self._state_dir / "release_history.jsonl"
        with history_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    async def _read_commits(self, rev_range: str, limit: int) -> list[dict[str, Any]]:
        fmt = f"%H{_GIT_LOG_SEP}%h{_GIT_LOG_SEP}%s{_GIT_LOG_SEP}%an{_GIT_LOG_SEP}%cI{_GIT_REC_SEP}"
        code, out, _ = await self._run_git("log", f"-n{limit}", f"--format={fmt}", rev_range)
        if code != 0 or not out:
            return []
        commits: list[dict[str, Any]] = []
        for rec in out.split(_GIT_REC_SEP):
            rec_clean = rec.strip()
            if not rec_clean:
                continue
            parts = rec_clean.split(_GIT_LOG_SEP)
            if len(parts) < 5:
                continue
            commits.append(
                {
                    "sha": parts[0],
                    "short_sha": parts[1],
                    "message": parts[2],
                    "author": parts[3],
                    "timestamp": parts[4],
                }
            )
        return commits

    async def _dirty_tracked_files(self) -> list[str]:
        code, out, _ = await self._run_git("status", "--porcelain", "--untracked-files=no")
        if code != 0 or not out:
            return []
        dirty: list[str] = []
        for line in out.splitlines():
            if not line.strip():
                continue
            path = line[3:].strip() if len(line) > 3 else line.strip()
            if path.startswith("data/"):
                continue
            dirty.append(path)
        return dirty

    async def get_update_status(
        self,
        *,
        fetch_remote: bool = False,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Return active version, release metadata, git status, and merged update timeline."""
        app_version = _read_pyproject_version(self._repo_root)
        alembic_revision = await self._get_alembic_revision()
        current_release = self._read_current_release()
        release_history = self._read_release_history(limit=limit)

        git_dir_exists = (self._repo_root / ".git").exists()
        if not git_dir_exists:
            timeline = self._build_timeline(
                release_history=release_history,
                pending_commits=[],
                applied_commits=[],
                head_sha=None,
            )
            return {
                "app_version": app_version,
                "alembic_revision": alembic_revision,
                "git_available": False,
                "branch": None,
                "detached": False,
                "head_sha": None,
                "head_short_sha": None,
                "head_message": None,
                "head_timestamp": None,
                "dirty": False,
                "dirty_files": [],
                "origin_main_sha": None,
                "ahead_count": 0,
                "behind_count": 0,
                "current_release": current_release,
                "release_matches_head": False,
                "release_history": release_history,
                "pending_commits": [],
                "recent_commits": [],
                "timeline": timeline,
            }

        if fetch_remote:
            await self._run_git_checked("fetch", "origin", "main", "--tags")

        code_head, head_sha, _ = await self._run_git("rev-parse", "HEAD")
        if code_head != 0 or not head_sha:
            timeline = self._build_timeline(
                release_history=release_history,
                pending_commits=[],
                applied_commits=[],
                head_sha=None,
            )
            return {
                "app_version": app_version,
                "alembic_revision": alembic_revision,
                "git_available": False,
                "branch": None,
                "detached": False,
                "head_sha": None,
                "head_short_sha": None,
                "head_message": None,
                "head_timestamp": None,
                "dirty": False,
                "dirty_files": [],
                "origin_main_sha": None,
                "ahead_count": 0,
                "behind_count": 0,
                "current_release": current_release,
                "release_matches_head": False,
                "release_history": release_history,
                "pending_commits": [],
                "recent_commits": [],
                "timeline": timeline,
            }

        _, branch_raw, _ = await self._run_git("rev-parse", "--abbrev-ref", "HEAD")
        detached = branch_raw == "HEAD"
        branch = None if detached else branch_raw

        dirty_files = await self._dirty_tracked_files()
        recent_commits = await self._read_commits("HEAD", limit=limit)
        head_commit = recent_commits[0] if recent_commits else None

        code_om, origin_main_raw, _ = await self._run_git("rev-parse", "origin/main")
        origin_main_sha: str | None = (
            origin_main_raw if code_om == 0 and origin_main_raw else None
        )
        ahead_count = 0
        behind_count = 0
        pending_commits: list[dict[str, Any]] = []
        if origin_main_sha:
            code_lr, lr_out, _ = await self._run_git(
                "rev-list", "--left-right", "--count", "HEAD...origin/main"
            )
            if code_lr == 0 and lr_out:
                parts = lr_out.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    ahead_count = int(parts[0])
                    behind_count = int(parts[1])
            if behind_count > 0:
                pending_commits = await self._read_commits("HEAD..origin/main", limit=15)

        release_sha = current_release.get("commit_sha") if current_release else None
        release_matches_head = bool(release_sha and release_sha == head_sha)

        timeline = self._build_timeline(
            release_history=release_history,
            pending_commits=pending_commits,
            applied_commits=recent_commits,
            head_sha=head_sha,
        )

        return {
            "app_version": app_version,
            "alembic_revision": alembic_revision,
            "git_available": True,
            "branch": branch,
            "detached": detached,
            "head_sha": head_sha,
            "head_short_sha": head_sha[:7],
            "head_message": head_commit["message"] if head_commit else None,
            "head_timestamp": head_commit["timestamp"] if head_commit else None,
            "dirty": len(dirty_files) > 0,
            "dirty_files": dirty_files,
            "origin_main_sha": origin_main_sha,
            "ahead_count": ahead_count,
            "behind_count": behind_count,
            "current_release": current_release,
            "release_matches_head": release_matches_head,
            "release_history": release_history,
            "pending_commits": pending_commits,
            "recent_commits": recent_commits,
            "timeline": timeline,
        }

    def _build_timeline(
        self,
        *,
        release_history: list[dict[str, Any]],
        pending_commits: list[dict[str, Any]],
        applied_commits: list[dict[str, Any]],
        head_sha: str | None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []

        for c in pending_commits:
            items.append(
                {
                    "id": f"pending-{c['sha']}",
                    "kind": "pending_commit",
                    "status": "pending",
                    "title": c["message"],
                    "sha": c["sha"],
                    "short_sha": c["short_sha"],
                    "tag": "origin/main",
                    "author": c["author"],
                    "timestamp": c["timestamp"],
                    "is_head": False,
                }
            )

        for r in release_history:
            evt = str(r.get("event") or "deployed")
            sha = str(r.get("commit_sha") or "")
            tag = str(r.get("tag") or r.get("branch") or "")
            items.append(
                {
                    "id": f"release-{evt}-{sha[:7]}-{r.get('timestamp_utc', '')}",
                    "kind": "release_event",
                    "status": evt,
                    "title": (
                        f"Deployed {tag}"
                        if evt == "deployed"
                        else f"Pulled {tag or 'main'}"
                        if evt == "pulled"
                        else f"Rolled back {tag}"
                    ),
                    "sha": sha or None,
                    "short_sha": sha[:7] if sha else None,
                    "tag": tag or None,
                    "author": str(r.get("actor_id") or r.get("source") or "server-deploy"),
                    "timestamp": str(r.get("timestamp_utc") or ""),
                    "is_head": bool(head_sha and sha == head_sha),
                }
            )

        for c in applied_commits:
            items.append(
                {
                    "id": f"commit-{c['sha']}",
                    "kind": "commit",
                    "status": "applied",
                    "title": c["message"],
                    "sha": c["sha"],
                    "short_sha": c["short_sha"],
                    "tag": None,
                    "author": c["author"],
                    "timestamp": c["timestamp"],
                    "is_head": bool(head_sha and c["sha"] == head_sha),
                }
            )

        # Keep pending commits at top, then sort rest by timestamp descending
        pending_items = [i for i in items if i["kind"] == "pending_commit"]
        rest = [i for i in items if i["kind"] != "pending_commit"]
        rest.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
        return pending_items + rest

    async def pull_main_branch(
        self,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
        run_migrations: bool = False,
    ) -> dict[str, Any]:
        """Safely fetch and fast-forward pull origin/main into the local checkout."""
        if not (self._repo_root / ".git").exists():
            raise ValidationError("Git repository (.git) not found in workspace")

        async with self._pull_lock:
            dirty_files = await self._dirty_tracked_files()
            if dirty_files:
                preview = ", ".join(dirty_files[:5])
                raise ConflictError(
                    f"Working tree has uncommitted tracked changes ({preview}); commit or stash before pulling main."
                )

            _, branch_raw, _ = await self._run_git("rev-parse", "--abbrev-ref", "HEAD")
            detached = branch_raw == "HEAD"
            if not detached and branch_raw != "main":
                raise ConflictError(
                    f"Refusing to pull main while on branch '{branch_raw}'. Switch to 'main' first."
                )

            prev_sha = await self._run_git_checked("rev-parse", "HEAD")
            await self._run_git_checked("fetch", "origin", "main", "--tags")
            origin_main_sha = await self._run_git_checked("rev-parse", "origin/main")

            if detached:
                code_anc, _, _ = await self._run_git(
                    "merge-base", "--is-ancestor", "HEAD", "origin/main"
                )
                if code_anc != 0:
                    raise ConflictError(
                        "Detached HEAD is not an ancestor of origin/main; refusing non-fast-forward switch."
                    )
                await self._run_git_checked("checkout", "-B", "main", "origin/main")
            else:
                await self._run_git_checked("pull", "--ff-only", "origin", "main")

            new_sha = await self._run_git_checked("rev-parse", "HEAD")
            already_up_to_date = prev_sha == new_sha

            changed_files: list[str] = []
            commits_pulled = 0
            if not already_up_to_date:
                diff_out = await self._run_git_checked("diff", "--name-only", prev_sha, new_sha)
                changed_files = [line.strip() for line in diff_out.splitlines() if line.strip()]
                _, cnt_out, _ = await self._run_git("rev-list", "--count", f"{prev_sha}..{new_sha}")
                if cnt_out.isdigit():
                    commits_pulled = int(cnt_out)

                now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._append_release_history(
                    {
                        "event": "pulled",
                        "source": "dashboard",
                        "branch": "main",
                        "commit_sha": new_sha,
                        "prev_sha": prev_sha,
                        "commits_pulled": commits_pulled,
                        "actor_id": actor_id,
                        "timestamp_utc": now_utc,
                    }
                )
                async with self._uow_factory() as uow:
                    await uow.audit.record(
                        correlation_id=correlation_id,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        action="system.pull_main",
                        entity_type="git_repository",
                        entity_id=0,
                        after={
                            "prev_sha": prev_sha,
                            "new_sha": new_sha,
                            "commits_pulled": commits_pulled,
                            "origin_main_sha": origin_main_sha,
                        },
                    )

            migrations_changed = any(p.startswith("migrations/") for p in changed_files)
            deps_changed = any(
                p in ("requirements.lock", "pyproject.toml") or p.startswith("vendor/")
                for p in changed_files
            )
            frontend_changed = any(p.startswith("frontend/") for p in changed_files)
            restart_recommended = not already_up_to_date

            migrations_ran = False
            migrations_output: str | None = None
            if run_migrations and (migrations_changed or not already_up_to_date):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "alembic",
                    "upgrade",
                    "head",
                    cwd=str(self._repo_root),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=60.0)
                if proc.returncode != 0:
                    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
                    raise ValidationError(f"alembic upgrade head failed: {err_txt}")
                migrations_ran = True
                migrations_output = stdout_b.decode("utf-8", errors="replace").strip() or "ok"

            vps_finish_command: str | None = None
            if not already_up_to_date:
                if frontend_changed or deps_changed:
                    vps_finish_command = "bash deploy/server-deploy.sh --force"
                else:
                    vps_finish_command = (
                        "sudo systemctl restart oas-api oas-worker oas-mcp oas-scheduler"
                    )

            status = await self.get_update_status(fetch_remote=False)
            return {
                "already_up_to_date": already_up_to_date,
                "previous_sha": prev_sha,
                "new_sha": new_sha,
                "commits_pulled": commits_pulled,
                "changed_files_count": len(changed_files),
                "migrations_changed": migrations_changed,
                "deps_changed": deps_changed,
                "frontend_changed": frontend_changed,
                "restart_recommended": restart_recommended,
                "migrations_ran": migrations_ran,
                "migrations_output": migrations_output,
                "vps_finish_command": vps_finish_command,
                "status": status,
            }
