"""Synchronize OAS MCP config, cron jobs, skills, and OAS_AGENT_KEY into ~/.hermes/."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import yaml


def _upsert_env_var(env_path: Path, key: str, value: str) -> None:
    """Update or append `KEY=VALUE` in an existing .env file without clobbering other keys."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    prefix = f"{key}="
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith("#") and stripped.startswith(prefix):
            if not replaced:
                out_lines.append(f"{key}={value}")
                replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(out_lines).rstrip() + "\n", encoding="utf-8")
    if os.name != "nt":
        env_path.chmod(0o600)


def _read_repo_env_key(repo_env_path: Path, key: str) -> str | None:
    """Read a specific key from local .env or process environment without mutating it."""
    env_val = os.environ.get(key, "").strip()
    if env_val:
        return env_val
    if not repo_env_path.exists():
        return None
    prefix = f"{key}="
    for raw in repo_env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or not line.startswith(prefix):
            continue
        val = line[len(prefix) :].strip().strip('"').strip("'")
        if val:
            return val
    return None


def sync_hermes_home(
    *,
    repo_root: Path,
    hermes_dir: Path | None = None,
    mcp_url: str = "http://127.0.0.1:8765/mcp",
    agent_key: str | None = None,
) -> dict[str, Any]:
    """
    Configure ~/.hermes against OAS MCP server using hermes/cron.yaml, AGENTS.md, and skills.

    - Merges mcp_servers.oas into ~/.hermes/config.yaml without dropping existing user settings.
    - Generates ~/.hermes/cron/jobs.json from hermes/cron.yaml.
    - Copies hermes/AGENTS.md and hermes/skills/seo/*.md into ~/.hermes/.
    - Upserts only OAS_AGENT_KEY into ~/.hermes/.env (preserving existing keys, 0o600 on POSIX).
    """
    target_dir = (hermes_dir or (Path.home() / ".hermes")).expanduser()
    cron_dir = target_dir / "cron"
    skills_dir = target_dir / "skills" / "oas-seo"
    target_dir.mkdir(parents=True, exist_ok=True)
    cron_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)

    cron_yaml_path = repo_root / "hermes" / "cron.yaml"
    cron_raw: dict[str, Any] = {}
    if cron_yaml_path.exists():
        loaded = yaml.safe_load(cron_yaml_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cron_raw = loaded

    raw_mcp = cron_raw.get("mcp_server")
    mcp_cfg: dict[str, Any] = raw_mcp if isinstance(raw_mcp, dict) else {}
    resolved_url = str(mcp_cfg.get("http_url") or mcp_url)

    config_path = target_dir / "config.yaml"
    existing_cfg: dict[str, Any] = {}
    if config_path.exists():
        parsed_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if isinstance(parsed_cfg, dict):
            existing_cfg = parsed_cfg

    mcp_servers = existing_cfg.get("mcp_servers")
    if not isinstance(mcp_servers, dict):
        mcp_servers = {}
    mcp_servers["oas"] = {
        "url": resolved_url,
        "transport": "streamable_http",
        "headers": {
            "Authorization": "Bearer ${OAS_AGENT_KEY}",
            "Accept": "application/json, text/event-stream",
        },
        "timeout": 120,
    }
    existing_cfg["mcp_servers"] = mcp_servers
    config_path.write_text(yaml.safe_dump(existing_cfg, sort_keys=False), encoding="utf-8")

    # Translate hermes/cron.yaml jobs into ~/.hermes/cron/jobs.json
    jobs_out: list[dict[str, Any]] = []
    raw_jobs = cron_raw.get("jobs")
    if isinstance(raw_jobs, list):
        for item in raw_jobs:
            if not isinstance(item, dict) or not item.get("id") or not item.get("schedule"):
                continue
            tool_name = str(item.get("tool") or "").strip()
            args_obj = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
            follow_up = str(item.get("follow_up_prompt") or "").strip()
            prompt_parts = [f"Call OAS MCP tool `{tool_name}` with arguments {json.dumps(args_obj)}."]
            if follow_up:
                prompt_parts.append(follow_up)
            jobs_out.append(
                {
                    "id": str(item["id"]),
                    "schedule": str(item["schedule"]),
                    "mcp_server": "oas",
                    "tool": tool_name,
                    "arguments": args_obj,
                    "follow_up_prompt": follow_up or None,
                    "prompt": " ".join(prompt_parts),
                    "enabled": True,
                }
            )

    jobs_json_path = cron_dir / "jobs.json"
    jobs_json_path.write_text(json.dumps({"jobs": jobs_out}, indent=2) + "\n", encoding="utf-8")

    # Copy AGENTS.md & SEO skills
    agents_src = repo_root / "hermes" / "AGENTS.md"
    if agents_src.exists():
        shutil.copy2(agents_src, target_dir / "OAS_AGENTS.md")

    skills_copied = 0
    src_skills_dir = repo_root / "hermes" / "skills" / "seo"
    if src_skills_dir.exists():
        for md_file in sorted(src_skills_dir.glob("*.md")):
            shutil.copy2(md_file, skills_dir / md_file.name)
            skills_copied += 1

    # Safely upsert only OAS_AGENT_KEY into ~/.hermes/.env
    resolved_key = agent_key or _read_repo_env_key(repo_root / ".env", "OAS_AGENT_KEY")
    env_updated = False
    env_path = target_dir / ".env"
    if resolved_key:
        _upsert_env_var(env_path, "OAS_AGENT_KEY", resolved_key)
        env_updated = True

    return {
        "hermes_dir": str(target_dir),
        "config_path": str(config_path),
        "jobs_path": str(jobs_json_path),
        "jobs_count": len(jobs_out),
        "skills_copied": skills_copied,
        "mcp_url": resolved_url,
        "agent_key_configured": env_updated,
        "env_path": str(env_path),
    }


def inspect_hermes_home(*, hermes_dir: Path | None = None) -> dict[str, Any]:
    """Inspect local ~/.hermes presence and OAS MCP/cron configuration status."""
    target_dir = (hermes_dir or (Path.home() / ".hermes")).expanduser()
    config_path = target_dir / "config.yaml"
    jobs_path = target_dir / "cron" / "jobs.json"
    env_path = target_dir / ".env"

    has_oas_mcp = False
    mcp_url: str | None = None
    if config_path.exists():
        try:
            cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("mcp_servers"), dict):
                oas_entry = cfg["mcp_servers"].get("oas")
                if isinstance(oas_entry, dict) and oas_entry.get("url"):
                    has_oas_mcp = True
                    mcp_url = str(oas_entry["url"])
        except Exception:
            pass

    jobs_count = 0
    if jobs_path.exists():
        try:
            data = json.loads(jobs_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("jobs"), list):
                jobs_count = len(data["jobs"])
        except Exception:
            pass

    has_agent_key = _read_repo_env_key(env_path, "OAS_AGENT_KEY") is not None
    return {
        "exists": target_dir.exists(),
        "hermes_dir": str(target_dir),
        "has_oas_mcp": has_oas_mcp,
        "mcp_url": mcp_url,
        "jobs_count": jobs_count,
        "has_agent_key": has_agent_key,
    }
