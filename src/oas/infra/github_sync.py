"""Async GitHub REST client for bi-directional Issues and Pull Requests sync."""

from __future__ import annotations

import asyncio
import base64
import re
from datetime import datetime
from typing import Any

import httpx

from oas.domain.errors import ExternalRateLimitError, GitHubPermissionError, ValidationError

_ISSUE_REF_RE = re.compile(
    r"\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)\s+#(\d+)\b",
    re.IGNORECASE,
)
_OAS_BUG_ID_RE = re.compile(r"OAS Bug ID:\s*#(\d+)\b", re.IGNORECASE)


def _extract_github_error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except ValueError:
        pass
    return resp.text[:300]


def _github_retry_after_seconds(resp: httpx.Response, default: int = 600) -> int:
    raw = resp.headers.get("Retry-After")
    if raw and raw.isdigit():
        return max(60, min(3600, int(raw)))
    return default


def _parse_github_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def _infer_severity_from_labels(labels: list[dict[str, Any]]) -> str:
    names = {str(lb.get("name") or "").lower() for lb in labels}
    for sev in ("critical", "high", "medium", "low"):
        if sev in names or f"severity:{sev}" in names or f"priority:{sev}" in names:
            return sev
    return "medium"


class GitHubSyncClient:
    """Async GitHub Issues and PRs adapter using OAS_GITHUB_TOKEN + OAS_GITHUB_REPO."""

    API_BASE = "https://api.github.com"

    def __init__(
        self,
        *,
        github_repo: str | None,
        github_token: str | None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._repo = github_repo.strip() if github_repo else None
        self._token = github_token.strip() if github_token else None
        self._http = http_client

    @property
    def is_configured(self) -> bool:
        return bool(self._repo and self._token)

    def _headers(self) -> dict[str, str]:
        if not self._repo or not self._token:
            raise ValidationError("OAS_GITHUB_REPO and OAS_GITHUB_TOKEN must be configured")
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers_extra: dict[str, str] | None = None,
        allow_not_modified: bool = False,
    ) -> httpx.Response:
        headers = self._headers()
        if headers_extra:
            headers.update(headers_extra)
        assert self._repo is not None
        url = f"{self.API_BASE}/repos/{self._repo}{path}"
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.request(method, url, headers=headers, params=params, json=json_body)
            if allow_not_modified and resp.status_code == 304:
                return resp
            if resp.status_code in {403, 429} and "rate limit" in resp.text.lower():
                raise ExternalRateLimitError(
                    f"GitHub API rate limit exceeded ({resp.status_code})",
                    retry_after_seconds=600,
                )
            resp.raise_for_status()
            return resp
        finally:
            if close_after:
                await client.aclose()

    async def list_issues_conditional(
        self,
        *,
        labels: list[str] | None = None,
        per_page: int = 100,
        if_none_match: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, bool]:
        """List open and closed GitHub Issues using optional ETag If-None-Match."""
        params: dict[str, Any] = {
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": min(max(1, per_page), 100),
        }
        if labels:
            params["labels"] = ",".join(lb.strip() for lb in labels if lb.strip())
        headers_extra = {"If-None-Match": if_none_match} if if_none_match else None
        resp = await self._request(
            "GET",
            "/issues",
            params=params,
            headers_extra=headers_extra,
            allow_not_modified=True,
        )
        if resp.status_code == 304:
            return [], if_none_match, True
        new_etag = resp.headers.get("ETag") or resp.headers.get("etag")
        issues: list[dict[str, Any]] = []
        for item in resp.json():
            # GitHub /issues endpoint includes PRs unless filtered out
            if "pull_request" in item:
                continue
            raw_labels = list(item.get("labels") or [])
            gh_state = str(item.get("state") or "open").lower()
            user_obj = item.get("user") or {}
            issues.append(
                {
                    "issue_number": int(item["number"]),
                    "issue_url": str(item["html_url"]),
                    "title": str(item.get("title") or ""),
                    "description": str(item.get("body") or ""),
                    "severity": _infer_severity_from_labels(raw_labels),
                    "status": "resolved" if gh_state == "closed" else "open",
                    "created_by": f"github:{user_obj.get('login') or 'unknown'}",
                }
            )
        return issues, new_etag, False

    async def list_issues(
        self, *, labels: list[str] | None = None, per_page: int = 100
    ) -> list[dict[str, Any]]:
        """List open and closed GitHub Issues (excluding pull requests) ordered by recent update."""
        issues, _, _ = await self.list_issues_conditional(labels=labels, per_page=per_page)
        return issues

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title[:255], "body": body}
        if labels:
            payload["labels"] = labels
        resp = await self._request("POST", "/issues", json_body=payload)
        data = resp.json()
        return {
            "issue_number": int(data["number"]),
            "issue_url": str(data["html_url"]),
        }

    async def list_pulls_conditional(
        self, *, per_page: int = 100, if_none_match: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None, bool]:
        """List open, draft, closed, and merged GitHub PRs using optional ETag If-None-Match."""
        headers_extra = {"If-None-Match": if_none_match} if if_none_match else None
        resp = await self._request(
            "GET",
            "/pulls",
            params={
                "state": "all",
                "sort": "updated",
                "direction": "desc",
                "per_page": min(max(1, per_page), 100),
            },
            headers_extra=headers_extra,
            allow_not_modified=True,
        )
        if resp.status_code == 304:
            return [], if_none_match, True
        new_etag = resp.headers.get("ETag") or resp.headers.get("etag")
        pulls: list[dict[str, Any]] = []
        for item in resp.json():
            merged_dt = _parse_github_dt(item.get("merged_at"))
            gh_state = str(item.get("state") or "open").lower()
            is_draft = bool(item.get("draft"))
            if merged_dt is not None:
                status = "merged"
            elif gh_state == "closed":
                status = "closed"
            elif is_draft:
                status = "draft"
            else:
                status = "open"
            head = item.get("head") or {}
            body = str(item.get("body") or "")
            referenced_issue_numbers = sorted(
                {int(m.group(1)) for m in _ISSUE_REF_RE.finditer(body)}
            )
            referenced_oas_bug_ids = sorted(
                {int(m.group(1)) for m in _OAS_BUG_ID_RE.finditer(body)}
            )
            pulls.append(
                {
                    "pr_number": int(item["number"]),
                    "title": str(item.get("title") or ""),
                    "branch_name": str(head.get("ref") or ""),
                    "head_sha": str(head.get("sha") or ""),
                    "body": body,
                    "status": status,
                    "github_url": str(item["html_url"]),
                    "merged_at": merged_dt,
                    "referenced_issue_numbers": referenced_issue_numbers,
                    "referenced_oas_bug_ids": referenced_oas_bug_ids,
                }
            )
        return pulls, new_etag, False

    async def list_pulls(self, *, per_page: int = 100) -> list[dict[str, Any]]:
        """List open, draft, closed, and merged GitHub Pull Requests ordered by recent update."""
        pulls, _, _ = await self.list_pulls_conditional(per_page=per_page)
        return pulls

    async def trigger_workflow_dispatch(
        self,
        workflow_id: str,
        *,
        ref: str = "main",
        inputs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Trigger a GitHub Actions workflow_dispatch event (returns HTTP 204)."""
        clean_wf = workflow_id.strip()
        if not clean_wf or "/" in clean_wf or "\\" in clean_wf or ".." in clean_wf:
            raise ValidationError("Invalid workflow filename or ID")
        clean_ref = ref.strip() or "main"
        payload: dict[str, Any] = {"ref": clean_ref}
        if inputs:
            payload["inputs"] = {str(k): str(v) for k, v in inputs.items()}
        try:
            await self._request(
                "POST",
                f"/actions/workflows/{clean_wf}/dispatches",
                json_body=payload,
            )
        except httpx.HTTPStatusError as exc:
            raise ValidationError(
                f"GitHub workflow_dispatch failed ({exc.response.status_code}): "
                f"{exc.response.text[:300]}"
            ) from exc
        return {
            "dispatched": True,
            "workflow": clean_wf,
            "ref": clean_ref,
            "inputs": payload.get("inputs", {}),
        }

    async def _request_absolute_repo(
        self,
        method: str,
        repo_slug: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_statuses: set[int] | None = None,
    ) -> httpx.Response:
        if not self._token:
            raise ValidationError("OAS_GITHUB_TOKEN must be configured for GitHub operations")
        clean_repo = repo_slug.strip().strip("/")
        if "/" not in clean_repo or len(clean_repo.split("/")) != 2:
            raise ValidationError(f"Invalid GitHub repo slug '{repo_slug}' (expected owner/repo)")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        url = f"{self.API_BASE}/repos/{clean_repo}{path}"
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.request(method, url, headers=headers, params=params, json=json_body)
            detail_msg = _extract_github_error_message(resp) if resp.status_code >= 400 else ""
            if resp.status_code in {403, 429} and (
                "rate limit" in detail_msg.lower()
                or resp.headers.get("X-RateLimit-Remaining") == "0"
            ):
                raise ExternalRateLimitError(
                    f"GitHub API rate limit exceeded ({resp.status_code}): {detail_msg}",
                    retry_after_seconds=_github_retry_after_seconds(resp),
                )
            if allow_statuses and resp.status_code in allow_statuses:
                return resp
            if resp.status_code == 403:
                msg_low = detail_msg.lower()
                if "fork" in msg_low and "disabled" in msg_low:
                    err_code = "GITHUB_FORK_DISABLED"
                elif path == "/forks" or "personal access token" in msg_low or "accessible" in msg_low:
                    err_code = "GITHUB_FORK_FORBIDDEN"
                else:
                    err_code = "GITHUB_API_FORBIDDEN"
                raise GitHubPermissionError(
                    err_code,
                    f"GitHub API 403 Forbidden for {clean_repo}{path}: {detail_msg or 'Forbidden'}",
                    repo_slug=clean_repo,
                )
            resp.raise_for_status()
            return resp
        finally:
            if close_after:
                await client.aclose()

    async def inspect_external_repo(self, repo_slug: str, *, target_file: str = "README.md") -> dict[str, Any]:
        """Inspect an external GitHub repository's default branch, CONTRIBUTING guide, and README snippet."""
        meta_resp = await self._request_absolute_repo("GET", repo_slug, "")
        meta = meta_resp.json()
        default_branch = str(meta.get("default_branch") or "main")

        contributing_text: str | None = None
        for contrib_path in ("CONTRIBUTING.md", "contributing.md"):
            c_resp = await self._request_absolute_repo(
                "GET",
                repo_slug,
                f"/contents/{contrib_path}",
                params={"ref": default_branch},
                allow_statuses={404},
            )
            if c_resp.status_code == 200:
                raw_b64 = str(c_resp.json().get("content") or "")
                try:
                    contributing_text = base64.b64decode(raw_b64).decode("utf-8", errors="replace")[:3000]
                except Exception:
                    contributing_text = None
                break

        readme_resp = await self._request_absolute_repo(
            "GET",
            repo_slug,
            f"/contents/{target_file.lstrip('/')}",
            params={"ref": default_branch},
            allow_statuses={404},
        )
        readme_sha: str | None = None
        readme_text = ""
        if readme_resp.status_code == 200:
            rj = readme_resp.json()
            readme_sha = str(rj.get("sha") or "") or None
            raw_b64 = str(rj.get("content") or "")
            try:
                readme_text = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
            except Exception:
                readme_text = ""

        return {
            "repo": repo_slug,
            "default_branch": default_branch,
            "stars": int(meta.get("stargazers_count") or 0),
            "description": str(meta.get("description") or ""),
            "archived": bool(meta.get("archived")),
            "disabled": bool(meta.get("disabled")),
            "allow_forking": meta.get("allow_forking", True),
            "contributing_excerpt": contributing_text,
            "target_file": target_file,
            "target_file_sha": readme_sha,
            "target_file_excerpt": readme_text[:4000],
            "target_file_full": readme_text,
        }

    async def open_external_awesome_pr(
        self,
        *,
        repo_slug: str,
        branch_name: str,
        file_path: str,
        updated_content: str,
        commit_message: str,
        pr_title: str,
        pr_body: str,
        draft: bool = True,
    ) -> dict[str, Any]:
        """Fork an external awesome-list repo, commit a branch update, and open a PR."""
        if branch_name in {"main", "master"}:
            raise ValidationError("Branch name cannot be main or master")

        meta_resp = await self._request_absolute_repo("GET", repo_slug, "")
        meta = meta_resp.json()
        default_branch = str(meta.get("default_branch") or "main")
        if bool(meta.get("archived")) or bool(meta.get("disabled")):
            raise GitHubPermissionError(
                "GITHUB_REPO_ARCHIVED",
                f"Repository '{repo_slug}' is archived or disabled and cannot accept PRs",
                repo_slug=repo_slug,
                default_branch=default_branch,
            )
        if meta.get("allow_forking") is False:
            raise GitHubPermissionError(
                "GITHUB_FORK_DISABLED",
                f"Repository '{repo_slug}' has disabled forking",
                repo_slug=repo_slug,
                default_branch=default_branch,
            )

        ref_resp = await self._request_absolute_repo(
            "GET", repo_slug, f"/git/ref/heads/{default_branch}"
        )
        base_sha = str(ref_resp.json()["object"]["sha"])

        try:
            fork_resp = await self._request_absolute_repo(
                "POST", repo_slug, "/forks", json_body={}, allow_statuses={200, 201, 202}
            )
        except GitHubPermissionError as exc:
            raise GitHubPermissionError(
                exc.code,
                exc.reason,
                repo_slug=repo_slug,
                default_branch=default_branch,
                status_code=exc.status_code,
            ) from exc
        fork_data = fork_resp.json()
        fork_full_name = str(fork_data.get("full_name") or "")
        fork_owner = str((fork_data.get("owner") or {}).get("login") or "")
        if not fork_full_name or not fork_owner:
            raise ValidationError("GitHub fork response missing owner/full_name")

        # Create branch on fork (ignore 422 if branch already exists; retry briefly if async 202 fork is initializing)
        for attempt in range(3):
            try:
                await self._request_absolute_repo(
                    "POST",
                    fork_full_name,
                    "/git/refs",
                    json_body={"ref": f"refs/heads/{branch_name}", "sha": base_sha},
                    allow_statuses={201, 422},
                )
                break
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {404, 409} and attempt < 2:
                    await asyncio.sleep(1.0)
                    continue
                raise

        # Resolve current file SHA on fork branch
        clean_file = file_path.lstrip("/")
        file_resp = await self._request_absolute_repo(
            "GET",
            fork_full_name,
            f"/contents/{clean_file}",
            params={"ref": branch_name},
        )
        file_sha = str(file_resp.json()["sha"])

        encoded = base64.b64encode(updated_content.encode("utf-8")).decode("ascii")
        await self._request_absolute_repo(
            "PUT",
            fork_full_name,
            f"/contents/{clean_file}",
            json_body={
                "message": commit_message[:200],
                "content": encoded,
                "sha": file_sha,
                "branch": branch_name,
            },
        )

        pr_resp = await self._request_absolute_repo(
            "POST",
            repo_slug,
            "/pulls",
            json_body={
                "title": pr_title[:255],
                "body": pr_body,
                "head": f"{fork_owner}:{branch_name}",
                "base": default_branch,
                "draft": draft,
            },
        )
        pr_json = pr_resp.json()
        return {
            "repo": repo_slug,
            "fork_repo": fork_full_name,
            "branch_name": branch_name,
            "pr_number": int(pr_json["number"]),
            "pr_url": str(pr_json["html_url"]),
            "status": "draft" if bool(pr_json.get("draft")) else "open",
        }
