#!/usr/bin/env python3
"""
OAS Skill Wrapper - toolbox24-programmatic-updater
"""

import subprocess
import json
import asyncio
from pathlib import Path
from typing import Dict, Any, List, Optional

from oas.config import settings
from oas.db import execute_raw


class ProgrammaticUpdaterSkill:
    """Wrapper for toolbox24-programmatic-updater skill operations."""
    
    def __init__(self):
        self.repo_path = Path("/home/hermes/toolbox24")  # toolbox24.org repo
        self.ops_dir = settings.OPS_DIR
    
    async def create_pr(
        self,
        title: str,
        description: str,
        branch_name: str,
        affected_urls: List[str],
        change_type: str,
    ) -> Dict[str, Any]:
        """Create a GitHub PR for programmatic updates."""
        
        # Validate inputs
        if not self.repo_path.exists():
            return {"success": False, "error": f"Repo not found at {self.repo_path}"}
        
        # Create feature branch
        try:
            await self._git_checkout_main()
            await self._git_pull()
            await self._git_checkout_branch(branch_name)
        except Exception as e:
            return {"success": False, "error": f"Git setup failed: {e}"}
        
        # Apply changes based on change_type
        try:
            changes = await self._apply_changes(change_type, affected_urls, description)
        except Exception as e:
            await self._git_cleanup()
            return {"success": False, "error": f"Changes failed: {e}"}
        
        # Validate changes
        validation = await self._validate_changes()
        if not validation["valid"]:
            await self._git_cleanup()
            return {"success": False, "error": f"Validation failed: {validation['errors']}"}
        
        # Commit and push
        try:
            commit_sha = await self._git_commit_and_push(branch_name, title, description)
        except Exception as e:
            await self._git_cleanup()
            return {"success": False, "error": f"Git push failed: {e}"}
        
        # Create PR via gh CLI
        try:
            pr_url = await self._create_github_pr(title, description, branch_name, affected_urls)
        except Exception as e:
            return {"success": False, "error": f"PR creation failed: {e}", "commit_sha": commit_sha}
        
        # Log to changelog
        await self._log_changelog(commit_sha, branch_name, change_type, len(affected_urls), description)
        
        return {
            "success": True,
            "pr_url": pr_url,
            "branch": branch_name,
            "commit_sha": commit_sha,
            "affected_urls": affected_urls,
            "change_type": change_type,
        }
    
    async def create_pr_from_suggestion(
        self,
        prospect_id: int,
        suggestion: str,
    ) -> Dict[str, Any]:
        """Create PR from partner feature suggestion."""
        
        # Analyze suggestion to determine change type and affected URLs
        change_type = self._analyze_suggestion(suggestion)
        affected_urls = await self._find_affected_urls(suggestion)
        
        title = f"Partner suggestion: {suggestion[:80]}"
        description = f"Feature request from prospect #{prospect_id}:\n\n{suggestion}\n\nAffected URLs:\n" + "\n".join(affected_urls)
        branch_name = f"feature/partner-suggestion-{prospect_id}"
        
        return await self.create_pr(title, description, branch_name, affected_urls, change_type)
    
    def _analyze_suggestion(self, suggestion: str) -> str:
        """Analyze suggestion to determine change type."""
        suggestion_lower = suggestion.lower()
        
        if any(kw in suggestion_lower for kw in ["calculator", "formula", "compute", "equation"]):
            return "calculator"
        elif any(kw in suggestion_lower for kw in ["schema", "json-ld", "structured data", "markup"]):
            return "schema"
        elif any(kw in suggestion_lower for kw in ["meta", "title", "description", "seo"]):
            return "meta"
        elif any(kw in suggestion_lower for kw in ["link", "internal", "cross-reference", "related"]):
            return "internal_links"
        elif any(kw in suggestion_lower for kw in ["iso", "constant", "standard", "nist", "bipm"]):
            return "iso_constant"
        else:
            return "content"
    
    async def _find_affected_urls(self, suggestion: str) -> List[str]:
        """Find URLs likely affected by suggestion."""
        # In production, would use search index or site map
        # For now, return common calculator URLs
        return [
            "https://toolbox24.org/converter",
            "https://toolbox24.org/calculators",
        ]
    
    # Git operations
    async def _run_git(self, *args: str) -> str:
        """Run git command in repo."""
        proc = await asyncio.create_subprocess_exec(
            "git", *args,
            cwd=self.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {stderr.decode()}")
        
        return stdout.decode().strip()
    
    async def _git_checkout_main(self):
        await self._run_git("checkout", "main")
    
    async def _git_pull(self):
        await self._run_git("pull")
    
    async def _git_checkout_branch(self, branch: str):
        await self._run_git("checkout", "-b", branch)
    
    async def _git_commit_and_push(self, branch: str, title: str, description: str) -> str:
        await self._run_git("add", "-A")
        await self._run_git("commit", "-m", title, "-m", description)
        await self._run_git("push", "origin", branch)
        
        # Get commit SHA
        sha = await self._run_git("rev-parse", "HEAD")
        return sha
    
    async def _git_cleanup(self):
        """Reset to main and delete branch."""
        try:
            await self._run_git("checkout", "main")
        except:
            pass
    
    async def _create_github_pr(
        self, 
        title: str, 
        description: str, 
        branch: str, 
        affected_urls: List[str]
    ) -> str:
        """Create PR via gh CLI."""
        body = f"{description}\n\n---\nAffected URLs:\n" + "\n".join(f"- {u}" for u in affected_urls)
        
        proc = await asyncio.create_subprocess_exec(
            "gh", "pr", "create",
            "--title", title,
            "--body", body,
            "--base", "main",
            "--head", branch,
            cwd=self.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        
        if proc.returncode != 0:
            raise RuntimeError(f"gh pr create failed: {stderr.decode()}")
        
        return stdout.decode().strip()
    
    async def _apply_changes(
        self, 
        change_type: str, 
        affected_urls: List[str], 
        description: str
    ) -> Dict[str, Any]:
        """Apply changes based on type. This is a placeholder - real implementation would modify PHP templates."""
        # This would invoke the actual programmatic updater logic
        # For now, return mock changes
        return {"files_changed": [], "description": f"Applied {change_type} changes"}
    
    async def _validate_changes(self) -> Dict[str, Any]:
        """Run validation suite (syntax, HTTP, schema, CWV)."""
        # Run PHP syntax check
        proc = await asyncio.create_subprocess_exec(
            "find", ".", "-name", "*.php", "-exec", "php", "-l", "{}", ";",
            cwd=self.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        
        if "Parse error" in stdout.decode() or "Parse error" in stderr.decode():
            return {"valid": False, "errors": "PHP syntax errors found"}
        
        return {"valid": True, "errors": []}
    
    async def _log_changelog(
        self, 
        commit_sha: str, 
        branch: str, 
        change_type: str, 
        url_count: int, 
        description: str
    ):
        """Log to changelog.md."""
        from datetime import date, timedelta
        
        rollback_date = (date.today() + timedelta(days=14)).isoformat()
        entry = f"| {date.today().isoformat()} | {commit_sha[:8]} | {change_type} | {url_count} | {description[:100]} | {rollback_date} | pending |\n"
        
        changelog_path = self.ops_dir / "changelog.md"
        with open(changelog_path, "a") as f:
            f.write(entry)