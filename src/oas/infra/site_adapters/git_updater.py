"""Isolated git worktree programmatic updater with path guards and cross-platform validators."""

from __future__ import annotations

import asyncio
import difflib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from oas.domain.errors import ValidationError

_BRANCH_RE = re.compile(r"^[a-z0-9][a-z0-9/_-]{2,60}$")


class UpdateJsonMetaOp(BaseModel):
    op: Literal["update_json_meta"] = "update_json_meta"
    relative_path: str
    updates: dict[str, Any]


class ReplaceFileSectionOp(BaseModel):
    op: Literal["replace_file_section"] = "replace_file_section"
    relative_path: str
    target: str
    replacement: str


class UpdateTemplateBlockOp(BaseModel):
    op: Literal["update_template_block"] = "update_template_block"
    relative_path: str
    marker: str
    content: str


class CreateOrUpdateFileOp(BaseModel):
    op: Literal["create_or_update_file"] = "create_or_update_file"
    relative_path: str
    content: str


PatchOperation = (
    UpdateJsonMetaOp | ReplaceFileSectionOp | UpdateTemplateBlockOp | CreateOrUpdateFileOp
)


_JSONLD_BLOCK_RE = re.compile(
    r"""<script\b[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)
_PROMPT_INJECTION_RE = re.compile(
    r"(ignore\s+(?:all\s+)?previous\s+instructions|disregard\s+(?:all\s+)?prior\s+instructions|<\s*\|im_start\|\s*>)",
    re.IGNORECASE,
)
_SQL_FORBIDDEN_RE = re.compile(
    r"\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|VIEW)\b|TRUNCATE\s+TABLE\b|ALTER\s+USER\b|GRANT\s+ALL\b|INTO\s+(?:OUTFILE|DUMPFILE)\b|(?:LOAD_FILE|SLEEP|BENCHMARK)\s*\()",
    re.IGNORECASE,
)


def _validate_sql_text(sql_text: str, filename: str) -> list[str]:
    """Validate generated SQL migrations against injection, unbalanced quotes, and destructive DDL."""
    errors: list[str] = []
    if _SQL_FORBIDDEN_RE.search(sql_text):
        errors.append(f"{filename}: rejected due to forbidden SQL keyword/function")
        return errors

    # Check balanced single quotes (handling '' and \') and parentheses outside string literals
    in_quote = False
    paren_depth = 0
    i = 0
    n = len(sql_text)
    stmts: list[str] = []
    stmt_start = 0
    while i < n:
        ch = sql_text[i]
        if in_quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "'":
                if i + 1 < n and sql_text[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
        else:
            if ch == "-" and i + 1 < n and sql_text[i + 1] == "-":
                nl = sql_text.find("\n", i)
                i = n if nl == -1 else nl + 1
                continue
            if ch == "'":
                in_quote = True
            elif ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
                if paren_depth < 0:
                    errors.append(f"{filename}: unbalanced ')' in SQL")
                    return errors
            elif ch == ";":
                stmts.append(sql_text[stmt_start:i])
                stmt_start = i + 1
        i += 1

    if in_quote:
        errors.append(f"{filename}: unterminated SQL string literal")
    if paren_depth != 0:
        errors.append(f"{filename}: unbalanced SQL parentheses")

    tail = sql_text[stmt_start:].strip()
    if tail:
        stmts.append(tail)

    for raw_stmt in stmts:
        cleaned = re.sub(r"--[^\n]*", "", raw_stmt).strip()
        if not cleaned:
            continue
        upper = cleaned.upper()
        if upper.startswith("UPDATE") and not re.search(r"\bWHERE\b", upper):
            errors.append(f"{filename}: UPDATE statement missing WHERE clause")
        if upper.startswith("DELETE") and not re.search(r"\bWHERE\b", upper):
            errors.append(f"{filename}: DELETE statement missing WHERE clause")
    return errors


class PatchPlan(BaseModel):
    """Structured patch plan applied inside an isolated git worktree."""

    title: str
    description: str
    branch_name: str
    change_type: str = "content"
    affected_urls: list[str] = Field(default_factory=list)
    operations: list[PatchOperation]
    bug_report_id: int | None = None
    goal_id: int | None = None

    @field_validator("branch_name")
    @classmethod
    def _validate_branch(cls, v: str) -> str:
        cleaned = v.strip()
        if ".." in cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
            raise ValueError("Invalid branch_name")
        if cleaned in {"main", "master"}:
            raise ValueError("Cannot target main or master branch")
        if not _BRANCH_RE.match(cleaned):
            raise ValueError("branch_name must match ^[a-z0-9][a-z0-9/_-]{2,60}$")
        return cleaned


def _resolve_contained_path(root: Path, relative_path: str) -> Path:
    """Resolve relative_path inside root and block path traversal."""
    rel = Path(relative_path)
    if rel.is_absolute():
        raise ValidationError(f"Absolute path forbidden in PatchPlan: {relative_path}")
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise ValidationError(f"Path traversal blocked: {relative_path}")
    return candidate


def _apply_operation(worktree_root: Path, op: PatchOperation) -> tuple[Path, str, str]:
    target_path = _resolve_contained_path(worktree_root, op.relative_path)
    if isinstance(op, CreateOrUpdateFileOp):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        before = target_path.read_text(encoding="utf-8") if target_path.exists() else ""
        after = op.content
        target_path.write_text(after, encoding="utf-8")
        return target_path, before, after

    if not target_path.exists():
        raise ValidationError(f"Target file does not exist: {op.relative_path}")
    before = target_path.read_text(encoding="utf-8")

    if isinstance(op, UpdateJsonMetaOp):
        parsed = json.loads(before)
        if not isinstance(parsed, dict):
            raise ValidationError(f"Expected JSON object in {op.relative_path}")
        parsed.update(op.updates)
        after = json.dumps(parsed, indent=2) + "\n"
    elif isinstance(op, ReplaceFileSectionOp):
        if op.target not in before:
            raise ValidationError(f"Target substring not found in {op.relative_path}")
        after = before.replace(op.target, op.replacement, 1)
    else:
        start_tag = f"<!-- OAS:{op.marker}:START -->"
        end_tag = f"<!-- OAS:{op.marker}:END -->"
        if start_tag not in before or end_tag not in before:
            raise ValidationError(f"Marker block '{op.marker}' not found in {op.relative_path}")
        prefix, rest = before.split(start_tag, 1)
        _, suffix = rest.split(end_tag, 1)
        after = f"{prefix}{start_tag}\n{op.content}\n{end_tag}{suffix}"

    target_path.write_text(after, encoding="utf-8")
    return target_path, before, after


async def _validate_changed_files(files: list[Path]) -> list[str]:
    """Run cross-platform Python, PHP-safe JSON-LD, anti-gaming, and optional php -l checks."""
    errors: list[str] = []
    php_bin = shutil.which("php")
    for file_path in files:
        suffix = file_path.suffix.lower()
        text = file_path.read_text(encoding="utf-8")
        if _PROMPT_INJECTION_RE.search(text):
            errors.append(f"{file_path.name}: rejected due to prompt-injection marker")
        if suffix == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                errors.append(f"{file_path.name}: invalid JSON ({exc})")
        elif suffix == ".sql":
            errors.extend(_validate_sql_text(text, file_path.name))
        elif suffix in {".html", ".htm"}:
            if "<html" in text.lower() and "</html>" not in text.lower():
                errors.append(f"{file_path.name}: unclosed <html> tag")
        if suffix in {".html", ".htm", ".php"}:
            for block_match in _JSONLD_BLOCK_RE.finditer(text):
                body = block_match.group(1).strip()
                # Skip dynamic PHP template blocks (Bug #5: avoid false JSON syntax errors)
                if not body or "<?" in body:
                    continue
                try:
                    json.loads(body)
                except ValueError as exc:
                    errors.append(f"{file_path.name}: invalid static JSON-LD ({exc})")
        if suffix == ".php" and php_bin is not None:
            proc = await asyncio.create_subprocess_exec(
                php_bin,
                "-l",
                str(file_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                errors.append(f"{file_path.name}: {(stderr or stdout).decode(errors='replace').strip()}")
    return errors


class GitUpdaterAdapter:
    """Applies PatchPlans in ephemeral git worktrees with atomic cleanup and GitHub REST PRs."""

    def __init__(
        self,
        *,
        repo_path: Path | None,
        github_repo: str | None,
        github_token: str | None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._repo_path = repo_path
        self._github_repo = github_repo
        self._github_token = github_token
        self._http = http_client

    async def _run_git(self, cwd: Path, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed: {stderr.decode(errors='replace').strip()}"
            )
        return stdout.decode(errors="replace").strip()

    async def _resolve_base_ref(self, repo: Path) -> str:
        for ref in ("origin/main", "main", "HEAD"):
            try:
                await self._run_git(repo, "rev-parse", "--verify", ref)
                return ref
            except RuntimeError:
                continue
        raise RuntimeError("Repository has no valid base branch/ref")

    async def execute_plan(
        self,
        plan: PatchPlan,
        *,
        dry_run: bool = True,
        draft_pr: bool = True,
    ) -> dict[str, Any]:
        if self._repo_path is None or not self._repo_path.exists():
            raise ValidationError("OAS_REPO_PATH is not configured or does not exist")

        repo = self._repo_path.resolve()
        base_ref = await self._resolve_base_ref(repo)
        tmp_dir = Path(tempfile.mkdtemp(prefix="oas-worktree-"))
        worktree_created = False
        branch_created = False

        try:
            await self._run_git(
                repo, "worktree", "add", "-b", plan.branch_name, str(tmp_dir), base_ref
            )
            worktree_created = True
            branch_created = True

            changed_paths: list[Path] = []
            diffs: list[str] = []
            for op in plan.operations:
                path, before, after = _apply_operation(tmp_dir, op)
                if path not in changed_paths:
                    changed_paths.append(path)
                diff_lines = difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile=f"a/{op.relative_path}",
                    tofile=f"b/{op.relative_path}",
                )
                diffs.append("".join(diff_lines))

            validation_errors = await _validate_changed_files(changed_paths)
            if validation_errors:
                raise ValidationError(f"Validation failed: {'; '.join(validation_errors)}")

            unified_diff = "\n".join(d for d in diffs if d)
            if dry_run:
                return {
                    "success": True,
                    "dry_run": True,
                    "branch": plan.branch_name,
                    "files_changed": [op.relative_path for op in plan.operations],
                    "diff": unified_diff,
                }

            await self._run_git(tmp_dir, "add", "--", *[op.relative_path for op in plan.operations])
            await self._run_git(tmp_dir, "commit", "-m", plan.title, "-m", plan.description)
            commit_sha = await self._run_git(tmp_dir, "rev-parse", "HEAD")
            await self._run_git(tmp_dir, "push", "origin", plan.branch_name)

            pr_url, pr_number = await self._create_github_pr(plan, draft=draft_pr)
            return {
                "success": True,
                "dry_run": False,
                "branch": plan.branch_name,
                "commit_sha": commit_sha,
                "pr_url": pr_url,
                "pr_number": pr_number,
                "draft": draft_pr,
                "files_changed": [op.relative_path for op in plan.operations],
            }
        finally:
            if worktree_created:
                try:
                    await self._run_git(repo, "worktree", "remove", "--force", str(tmp_dir))
                except RuntimeError:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            else:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            if branch_created and dry_run:
                try:
                    await self._run_git(repo, "branch", "-D", plan.branch_name)
                except RuntimeError:
                    pass
            elif branch_created:
                # Remove local worktree branch only on failure? Leave clean local repo regardless
                try:
                    await self._run_git(repo, "branch", "-D", plan.branch_name)
                except RuntimeError:
                    pass

    async def _create_github_pr(self, plan: PatchPlan, *, draft: bool) -> tuple[str, int]:
        if not self._github_repo or not self._github_token:
            raise ValidationError("OAS_GITHUB_REPO and OAS_GITHUB_TOKEN are required to create a PR")
        url = f"https://api.github.com/repos/{self._github_repo}/pulls"
        body = f"{plan.description}\n\nAffected URLs:\n" + "\n".join(
            f"- {u}" for u in plan.affected_urls
        )
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {self._github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json={
                    "title": plan.title,
                    "body": body,
                    "head": plan.branch_name,
                    "base": "main",
                    "draft": draft,
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            pr_url = str(payload["html_url"])
            raw_num = payload.get("number")
            if raw_num is not None:
                pr_number = int(raw_num)
            else:
                match = re.search(r"/pull/(\d+)", pr_url)
                pr_number = int(match.group(1)) if match else 0
            return pr_url, pr_number
        finally:
            if close_after:
                await client.aclose()
