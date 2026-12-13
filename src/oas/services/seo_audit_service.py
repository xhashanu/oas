"""Service orchestrating deterministic claude-seo audits, bug filing, and Auto-PR generation."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import urlparse, urlunparse

from pydantic import TypeAdapter

from oas.config import Settings
from oas.db.models import BugReport, SeoAudit, SeoAuditIssue
from oas.db.uow import UoWFactory
from oas.domain.enums import BugSource, GoalCadence, GoalType
from oas.domain.errors import NotFoundError, ValidationError
from oas.infra.seo_auditor import (
    SeoAuditor,
    SeoAuditResult,
    normalize_audit_url,
    suggest_llms_txt,
    suggest_robots_txt,
)
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.site_adapters.git_updater import (
    CreateOrUpdateFileOp,
    PatchOperation,
    PatchPlan,
)
from oas.services.analytics_service import AnalyticsService
from oas.services.sync_guard import SyncGuard, SyncOutcome
from oas.services.updater_service import UpdaterService

if TYPE_CHECKING:
    from oas.services.goal_service import GoalService

_PATCH_OP_ADAPTER = TypeAdapter(PatchOperation)
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9/_-]+$")


@runtime_checkable
class _IndexableCatalog(Protocol):
    async def list_indexable_urls(self) -> set[str]: ...


def _extract_origin(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme or "https", parsed.netloc, "", "", "", ""))


def sql_quote_str(value: str) -> str:
    """Safely escape and single-quote a string literal for MySQL/MariaDB SQL migration files."""
    cleaned = value.replace("\x00", "")
    escaped = (
        cleaned.replace("\\", "\\\\")
        .replace("'", "''")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f"'{escaped}'"


def _sanitize_slug_for_sql(raw_slug: str) -> str:
    slug = raw_slug.strip().strip("/").lower()
    if not slug:
        slug = "home"
    if not _SAFE_SLUG_RE.match(slug):
        raise ValidationError(f"Unsafe tool_slug '{raw_slug}' for SQL migration generation")
    return slug


class SeoAuditService:
    """Persist claude-seo audits, auto-create seo_audit BugReports, and prepare Auto-PRs."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        auditor: SeoAuditor,
        catalog: SiteCatalogAdapter,
        analytics: AnalyticsService,
        updater: UpdaterService,
        sync_guard: SyncGuard,
        goal_service: GoalService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._auditor = auditor
        self._catalog = catalog
        self._analytics = analytics
        self._updater = updater
        self._sync_guard = sync_guard
        self._goals = goal_service

    async def _load_expected_indexable(self) -> set[str] | None:
        if isinstance(self._catalog, _IndexableCatalog):
            try:
                urls = await self._catalog.list_indexable_urls()
                return {normalize_audit_url(u) for u in urls}
            except Exception:
                return None
        return None

    async def _persist_audit_result(
        self,
        res: SeoAuditResult,
        *,
        norm_url: str,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        critical_cnt = sum(1 for i in res.issues if i.severity == "critical")
        high_cnt = sum(1 for i in res.issues if i.severity == "high")

        async with self._uow_factory() as uow:
            bug_id: int | None = None
            severe_issues = [i for i in res.issues if i.severity in {"critical", "high"}]
            if severe_issues and not await uow.bugs.has_open_anomaly_for_url(
                norm_url, source=BugSource.SEO_AUDIT.value
            ):
                lead = next(
                    (i for i in severe_issues if i.severity == "critical"),
                    severe_issues[0],
                )
                summary_lines = [
                    f"- [{i.severity.upper()}] {i.rule_id}: {i.title} ({i.evidence})"
                    for i in severe_issues[:5]
                ]
                created_bug = await uow.bugs.create(
                    BugReport(
                        title=f"SEO/GEO: {lead.title[:190]}",
                        description="\n".join(summary_lines),
                        source=BugSource.SEO_AUDIT.value,
                        severity=lead.severity,
                        affected_url=norm_url,
                        created_by=actor_id,
                    )
                )
                bug_id = int(created_bug["id"])

            cwv = res.cwv_metrics or {}
            audit_row = SeoAudit(
                audit_type=res.audit_type or "page",
                page_url=res.page_url,
                http_status=res.http_status,
                canonical_url=res.canonical_url,
                is_noindex=res.is_noindex,
                overall_score=res.overall_score,
                technical_score=res.technical_score,
                onpage_score=res.onpage_score,
                schema_score=res.schema_score,
                geo_score=res.geo_score,
                cwv_lcp_ms=cwv.get("lcp_ms"),
                cwv_inp_ms=cwv.get("inp_ms"),
                cwv_cls=cwv.get("cls"),
                cwv_performance_score=cwv.get("performance_score"),
                cwv_source=cwv.get("source"),
                cwv_json=json.dumps(cwv),
                spa_hydration_json=json.dumps(res.spa_hydration or {}),
                geo_breakdown_json=json.dumps(res.geo_breakdown),
                detected_schemas_json=json.dumps(res.detected_schemas),
                issues_count_critical=critical_cnt,
                issues_count_high=high_cnt,
            )
            issue_rows = [
                SeoAuditIssue(
                    audit_id=0,
                    category=i.category,
                    rule_id=i.rule_id,
                    severity=i.severity,
                    title=i.title,
                    evidence=i.evidence,
                    recommended_fix=i.recommended_fix,
                    auto_fixable=i.auto_fixable,
                    status="open",
                    bug_report_id=bug_id if i.severity in {"critical", "high"} else None,
                )
                for i in res.issues
            ]
            persisted = await uow.seo_audits.create_audit_with_issues(audit_row, issue_rows)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="seo_audit.completed",
                entity_type="seo_audit",
                entity_id=persisted["id"],
                after={
                    "audit_type": res.audit_type,
                    "page_url": norm_url,
                    "overall_score": res.overall_score,
                    "geo_score": res.geo_score,
                    "critical": critical_cnt,
                    "high": high_cnt,
                    "cwv_source": cwv.get("source"),
                    "bug_report_id": bug_id,
                },
            )
            await uow.commit()
        return persisted

    async def audit_single_url(
        self,
        url: str,
        *,
        force: bool = False,
        check_internal_links: bool = False,
        check_spa: bool = False,
        fetch_cwv: bool | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Run or return cached SEO/GEO audit for one URL under SyncGuard cooldown."""
        norm_url = normalize_audit_url(url)
        cooldown_secs = max(0, int(self._settings.seo_audit_cooldown_hours) * 3600)
        do_cwv = (
            (self._settings.pagespeed_enabled and self._settings.env != "test")
            if fetch_cwv is None
            else bool(fetch_cwv)
        )
        do_spa = bool(check_spa)

        async def _runner(_state: dict[str, Any] | None) -> SyncOutcome:
            expected_indexable = await self._load_expected_indexable()
            res: SeoAuditResult = await self._auditor.audit_url(
                norm_url,
                expected_indexable_urls=expected_indexable,
                check_internal_links=check_internal_links,
                check_spa=do_spa,
                fetch_cwv=do_cwv,
            )
            persisted = await self._persist_audit_result(
                res,
                norm_url=norm_url,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            return SyncOutcome(payload=persisted)

        guard_out = await self._sync_guard.execute(
            f"seo_audit:{norm_url}",
            cooldown_seconds=cooldown_secs,
            force=force,
            actor_scope=actor_scope,
            runner=_runner,
        )
        if guard_out.get("skipped"):
            async with self._uow_factory() as uow:
                latest = await uow.seo_audits.get_latest_for_url(norm_url)
            if latest is not None:
                return {**latest, "cached": True, "skipped": True}
            bypass = await _runner(None)
            return {**bypass.payload, "cached": False, "skipped": False}

        return guard_out

    async def audit_sitemap_parity(
        self,
        *,
        origin: str | None = None,
        probe_limit: int | None = None,
        force: bool = False,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Validate sitemap.xml & child sitemaps vs. catalog indexables and probe for leaks/redirects/noindex."""
        target_origin = _extract_origin(origin or self._settings.site_base_url)
        sitemap_url = f"{target_origin}/sitemap.xml"
        cooldown_secs = max(0, int(self._settings.seo_audit_cooldown_hours) * 3600)
        eff_probe = max(1, min(probe_limit or self._settings.sitemap_probe_limit, 500))

        async def _runner(_state: dict[str, Any] | None) -> SyncOutcome:
            expected_indexable = await self._load_expected_indexable()
            verify_fn = getattr(self._catalog, "find_non_indexable_slugs", None)
            res = await self._auditor.audit_sitemap_parity(
                target_origin,
                expected_indexable_urls=expected_indexable,
                verify_non_indexable_slugs=verify_fn if callable(verify_fn) else None,
                probe_limit=eff_probe,
            )
            persisted = await self._persist_audit_result(
                res,
                norm_url=sitemap_url,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            return SyncOutcome(payload=persisted)

        guard_out = await self._sync_guard.execute(
            f"sitemap_parity:{target_origin}",
            cooldown_seconds=cooldown_secs,
            force=force,
            actor_scope=actor_scope,
            runner=_runner,
        )
        if guard_out.get("skipped"):
            async with self._uow_factory() as uow:
                latest = await uow.seo_audits.get_latest_for_url(sitemap_url)
            if latest is not None:
                return {**latest, "cached": True, "skipped": True}
            bypass = await _runner(None)
            return {**bypass.payload, "cached": False, "skipped": False}
        return guard_out

    async def run_batch(
        self,
        *,
        urls: list[str] | None = None,
        limit: int | None = None,
        force: bool = False,
        check_internal_links: bool = False,
        check_spa: bool = False,
        fetch_cwv: bool | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Audit explicit URLs or auto-selected GSC low-CTR/top-catalog opportunities."""
        max_batch = max(1, min(limit or self._settings.seo_audit_max_batch, self._settings.seo_audit_max_batch))
        target_urls: list[str] = []
        seen: set[str] = set()

        if urls:
            for raw in urls:
                cleaned = raw.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    target_urls.append(cleaned)
        else:
            opps, _ = await self._analytics.list_opportunities(limit=max_batch)
            for row in opps:
                u = str(row.get("page_url") or "").strip()
                if u and u not in seen:
                    seen.add(u)
                    target_urls.append(u)
            if not target_urls:
                indexable = await self._load_expected_indexable()
                if indexable:
                    for u in sorted(indexable)[: min(max_batch, 10)]:
                        target_urls.append(u)

        results: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        cached_count = 0
        critical_count = 0
        high_count = 0

        for u in target_urls[:max_batch]:
            try:
                out = await self.audit_single_url(
                    u,
                    force=force,
                    check_internal_links=check_internal_links,
                    check_spa=check_spa,
                    fetch_cwv=fetch_cwv,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
                results.append(out)
                if out.get("cached"):
                    cached_count += 1
                critical_count += int(out.get("issues_count_critical") or 0)
                high_count += int(out.get("issues_count_high") or 0)
            except Exception as exc:
                errors.append({"url": u, "error": f"{type(exc).__name__}: {exc}"})

        return {
            "requested_count": len(target_urls[:max_batch]),
            "audited_count": len(results),
            "cached_count": cached_count,
            "critical_count": critical_count,
            "high_count": high_count,
            "audits": results,
            "errors": errors,
        }

    async def list_audits(
        self,
        *,
        audit_type: str | None = None,
        min_overall: int | None = None,
        max_overall: int | None = None,
        has_critical: bool | None = None,
        page_url_substr: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """List persisted SEO audits together with aggregate KPI summary."""
        async with self._uow_factory() as uow:
            rows = await uow.seo_audits.list_filtered(
                audit_type=audit_type,
                min_overall=min_overall,
                max_overall=max_overall,
                has_critical=has_critical,
                page_url_substr=page_url_substr,
                limit=limit,
                offset=offset,
            )
            summary = await uow.seo_audits.summary_stats()
        return rows, summary

    async def get_audit_detail(self, audit_id: int) -> dict[str, Any]:
        """Return full SeoAudit row including granular issues."""
        async with self._uow_factory() as uow:
            row = await uow.seo_audits.get_by_id(audit_id)
        if row is None:
            raise NotFoundError(f"SEO audit #{audit_id} not found")
        return row

    def _build_toolbox24_migration_ops(
        self,
        *,
        audit_id: int,
        page_url: str,
        issues: list[dict[str, Any]],
        selected_issue_ids: set[int] | None,
        migrations_dir: str,
        audit_type: str = "page",
        geo_breakdown: dict[str, Any] | None = None,
    ) -> tuple[list[PatchOperation], list[dict[str, Any]], dict[int, str]]:
        """Build safe, selective SQL + JSON seed migrations targeting tools_seo_content / tools_registry."""
        raw_slug = urlparse(page_url).path.strip("/") or "home"
        is_sitemap_parity = audit_type == "sitemap_parity" or raw_slug.lower() == "sitemap.xml"
        is_non_tool_asset = is_sitemap_parity or "." in raw_slug.rsplit("/", 1)[-1]

        if is_sitemap_parity:
            safe_slug = "home"
            file_slug = "sitemap_parity"
            pretty_name = "Sitemap Parity"
        elif is_non_tool_asset:
            safe_slug = "home"
            file_slug = re.sub(r"[^a-z0-9_-]+", "_", raw_slug.lower()).strip("_") or "asset"
            pretty_name = file_slug.replace("-", " ").replace("_", " ").title()
        else:
            safe_slug = _sanitize_slug_for_sql(raw_slug)
            file_slug = safe_slug.replace("/", "__")
            pretty_name = safe_slug.replace("-", " ").replace("/", " ").title()

        remediation_proposals: list[dict[str, Any]] = []
        covered_issue_ids: list[int] = []
        selected_fields: dict[str, str] = {}
        suggested_json_ld: dict[str, Any] | None = None
        enable_indexable = False
        bulk_noindex_slugs: list[str] = []
        bulk_deindex_slugs: list[str] = []
        parity_meta = geo_breakdown or {}

        sitemap_rule_ids = {
            "SITEMAP_CHILD_ERROR",
            "SITEMAP_MISSING_INDEXABLE",
            "SITEMAP_NON_INDEXABLE_LEAK",
            "TECH_SITEMAP_REDIRECT_URL",
            "TECH_SITEMAP_ERROR_URL",
            "TECH_SITEMAP_NON_SELF_CANONICAL",
        }

        def _extract_safe_slugs_from_urls(urls: list[str]) -> list[str]:
            found: list[str] = []
            for raw_u in urls:
                cand = urlparse(str(raw_u)).path.strip("/").lower()
                if cand and cand != "sitemap.xml" and _SAFE_SLUG_RE.match(cand):
                    found.append(cand)
            return found

        for issue in issues:
            rid = str(issue["rule_id"])
            is_sitemap_rule = is_sitemap_parity and rid in sitemap_rule_ids
            if not issue.get("auto_fixable") and not is_sitemap_rule:
                continue
            iss_id = int(issue["id"]) if issue.get("id") is not None else None
            if selected_issue_ids is not None and iss_id is not None and iss_id not in selected_issue_ids:
                continue

            if rid in {
                "TECH_MISSING_ROBOTS_TXT",
                "TECH_SEARCH_BOT_BLOCKED",
                "GEO_AI_CRAWLER_BLOCKED",
                "GEO_MISSING_LLMS_TXT",
            }:
                continue

            proposal: dict[str, Any] = {
                "issue_id": iss_id,
                "rule_id": rid,
                "title": issue["title"],
                "recommended_fix": issue["recommended_fix"],
                "target_surface": (
                    "sitemap / tools_registry" if is_sitemap_rule else "tools_registry / tools_seo_content"
                ),
            }
            if rid in {"ONPAGE_MISSING_TITLE", "ONPAGE_TITLE_LENGTH"}:
                val = f"{pretty_name} - Free Online Tool | ToolBox24"[:256]
                selected_fields["meta_title"] = val
                proposal["suggested_meta_title"] = val
            elif rid == "ONPAGE_MISSING_H1":
                val = pretty_name[:256]
                selected_fields["h1_title"] = val
                proposal["suggested_h1_title"] = val
            elif rid in {"ONPAGE_MISSING_META_DESC", "ONPAGE_META_DESC_LENGTH"}:
                val = (
                    f"Free online {pretty_name} tool with accurate ISO/SI formulas, "
                    "instant calculations, and conversion tables."
                )[:512]
                selected_fields["meta_description"] = val
                proposal["suggested_meta_description"] = val
            elif rid in {"SCHEMA_NONE_DETECTED", "SCHEMA_MISSING_CORE_ENTITY"}:
                suggested_json_ld = {
                    "@context": "https://schema.org",
                    "@type": "WebApplication",
                    "name": pretty_name,
                    "url": page_url,
                    "applicationCategory": "UtilitiesApplication",
                    "operatingSystem": "Any",
                }
                proposal["suggested_json_ld"] = suggested_json_ld
            elif rid == "TECH_ACCIDENTAL_NOINDEX" and not is_non_tool_asset:
                enable_indexable = True
                proposal["suggested_registry_update"] = {"tool_slug": safe_slug, "is_indexable": 1}
            elif rid == "TECH_BULK_ACCIDENTAL_NOINDEX":
                urls_found = re.findall(r"https?://[^\s,\"'\]]+", str(issue.get("evidence") or ""))
                urls_found.extend(str(u) for u in (parity_meta.get("accidental_noindex_urls") or []))
                bulk_noindex_slugs.extend(_extract_safe_slugs_from_urls(urls_found))
                proposal["suggested_registry_bulk_slugs"] = sorted(set(bulk_noindex_slugs))
            elif rid == "TECH_SITEMAP_ERROR_URL":
                err_urls: list[str] = []
                for item in parity_meta.get("error_urls") or []:
                    if isinstance(item, dict) and int(item.get("status_code") or 0) in {404, 410}:
                        err_urls.append(str(item.get("url") or ""))
                for token in re.findall(r"https?://[^\s,\"'\]]+", str(issue.get("evidence") or "")):
                    err_urls.append(token)
                dead_slugs = _extract_safe_slugs_from_urls(err_urls)
                bulk_deindex_slugs.extend(dead_slugs)
                proposal["suggested_deindex_slugs"] = sorted(set(dead_slugs))
            elif rid == "SITEMAP_NON_INDEXABLE_LEAK":
                leak_urls = [str(u) for u in (parity_meta.get("confirmed_non_indexable_leaks_sample") or [])]
                leak_urls.extend(re.findall(r"https?://[^\s,\"'\]]+", str(issue.get("evidence") or "")))
                leak_slugs = _extract_safe_slugs_from_urls(leak_urls)
                bulk_deindex_slugs.extend(leak_slugs)
                proposal["suggested_deindex_slugs"] = sorted(set(leak_slugs))

            if iss_id is not None:
                covered_issue_ids.append(iss_id)
            remediation_proposals.append(proposal)

        ops: list[PatchOperation] = []
        artifact_paths_by_issue: dict[int, str] = {}
        clean_dir = migrations_dir.strip().strip("/\\") or "app/includes/migrations"
        json_rel = f"{clean_dir}/seo_audit_{audit_id}_{file_slug}.json"
        sql_rel = f"{clean_dir}/seo_audit_{audit_id}_{file_slug}.sql"

        sql_lines: list[str] = [
            f"-- ToolBox24 SEO Remediation Migration (OAS Audit #{audit_id})",
            f"-- URL: {page_url}",
            f"-- Issue IDs: {', '.join(str(i) for i in covered_issue_ids) or 'none'}",
            "",
        ]
        has_sql = False

        if enable_indexable and safe_slug != "home":
            has_sql = True
            sql_lines.append(
                f"UPDATE `tools_registry` SET `is_indexable` = 1, `updated_at` = NOW() "
                f"WHERE `tool_slug` = {sql_quote_str(safe_slug)};"
            )
            sql_lines.append("")

        if bulk_noindex_slugs:
            has_sql = True
            quoted_slugs = ", ".join(sql_quote_str(s) for s in sorted(set(bulk_noindex_slugs)))
            sql_lines.append(
                f"UPDATE `tools_registry` SET `is_indexable` = 1, `updated_at` = NOW() "
                f"WHERE `tool_slug` IN ({quoted_slugs});"
            )
            sql_lines.append("")

        if bulk_deindex_slugs:
            has_sql = True
            quoted_dead = ", ".join(sql_quote_str(s) for s in sorted(set(bulk_deindex_slugs)))
            sql_lines.append(
                f"UPDATE `tools_registry` SET `is_indexable` = 0, `updated_at` = NOW() "
                f"WHERE `tool_slug` IN ({quoted_dead});"
            )
            sql_lines.append("")

        if selected_fields and safe_slug != "home":
            has_sql = True
            col_names = ["tool_id", "language", *selected_fields.keys(), "updated_at"]
            col_sql = ", ".join(f"`{c}`" for c in col_names)
            sel_exprs = [
                "r.`tool_id`",
                "'english'",
                *(sql_quote_str(v) for v in selected_fields.values()),
                "NOW()",
            ]
            # Selective ON DUPLICATE KEY UPDATE: only touch columns tied to covered issue_ids
            update_exprs = [f"`{c}` = VALUES(`{c}`)" for c in selected_fields]
            update_exprs.append("`updated_at` = NOW()")
            sql_lines.extend(
                [
                    f"INSERT INTO `tools_seo_content` ({col_sql})",
                    f"SELECT {', '.join(sel_exprs)}",
                    "FROM `tools_registry` r",
                    f"WHERE r.`tool_slug` = {sql_quote_str(safe_slug)}",
                    "ON DUPLICATE KEY UPDATE",
                    "  " + ",\n  ".join(update_exprs) + ";",
                    "",
                ]
            )

        if has_sql or suggested_json_ld is not None or remediation_proposals:
            manifest = {
                "audit_id": audit_id,
                "audit_type": audit_type,
                "page_url": page_url,
                "tool_slug": safe_slug,
                "target_table": "tools_seo_content",
                "registry_table": "tools_registry",
                "language": "english",
                "issue_ids": covered_issue_ids,
                "rule_ids": [p["rule_id"] for p in remediation_proposals],
                "fields": selected_fields,
                "enable_indexable": enable_indexable,
                "bulk_noindex_slugs": sorted(set(bulk_noindex_slugs)),
                "bulk_deindex_slugs": sorted(set(bulk_deindex_slugs)),
                "suggested_json_ld": suggested_json_ld,
            }
            if has_sql:
                ops.append(
                    CreateOrUpdateFileOp(
                        relative_path=sql_rel,
                        content="\n".join(sql_lines),
                    )
                )
            if has_sql or suggested_json_ld is not None or (is_sitemap_parity and remediation_proposals):
                ops.append(
                    CreateOrUpdateFileOp(
                        relative_path=json_rel,
                        content=json.dumps(manifest, indent=2) + "\n",
                    )
                )

            primary_artifact = sql_rel if has_sql else json_rel
            for p in remediation_proposals:
                if has_sql:
                    p["migration_sql_path"] = sql_rel
                if has_sql or suggested_json_ld is not None or (is_sitemap_parity and remediation_proposals):
                    p["migration_json_path"] = json_rel
            for iid in covered_issue_ids:
                artifact_paths_by_issue[iid] = primary_artifact

        return ops, remediation_proposals, artifact_paths_by_issue

    async def generate_fix_pr(
        self,
        audit_id: int,
        *,
        patch_operations: list[dict[str, Any]] | None = None,
        create_root_ai_files: bool = True,
        emit_db_migrations: bool = True,
        issue_ids: list[int] | None = None,
        branch_name: str | None = None,
        dry_run: bool = True,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Synthesize root AI/robots files and deterministic SQL/JSON seed PRs validated in git worktree."""
        audit = await self.get_audit_detail(audit_id)
        audit_type = str(audit.get("audit_type") or "page")
        page_url = str(audit["page_url"])
        origin = _extract_origin(page_url)
        issues: list[dict[str, Any]] = list(audit.get("issues") or [])
        rule_ids = {str(i.get("rule_id") or "") for i in issues}
        geo_breakdown = dict(audit.get("geo_breakdown") or {})
        selected_issue_set = set(issue_ids) if issue_ids is not None else None

        public_dir = (self._settings.site_public_dir or ".").strip().strip("/\\")

        def _rel(filename: str) -> str:
            return f"{public_dir}/{filename}" if public_dir and public_dir != "." else filename

        operations: list[PatchOperation] = []
        if patch_operations:
            for raw_op in patch_operations:
                operations.append(_PATCH_OP_ADAPTER.validate_python(raw_op))
        elif create_root_ai_files:
            if rule_ids & {
                "TECH_MISSING_ROBOTS_TXT",
                "TECH_SEARCH_BOT_BLOCKED",
                "GEO_AI_CRAWLER_BLOCKED",
            }:
                operations.append(
                    CreateOrUpdateFileOp(
                        relative_path=_rel("robots.txt"),
                        content=suggest_robots_txt(origin=origin),
                    )
                )
            if "GEO_MISSING_LLMS_TXT" in rule_ids or (
                audit_type != "sitemap_parity" and not bool(geo_breakdown.get("llms_txt_present"))
            ):
                sample_links: list[tuple[str, str]] | None = None
                indexable = await self._load_expected_indexable()
                if indexable:
                    sample_links = [
                        (u.rsplit("/", 1)[-1].replace("-", " ").title() or "Home", u)
                        for u in sorted(indexable)[:20]
                    ]
                operations.append(
                    CreateOrUpdateFileOp(
                        relative_path=_rel("llms.txt"),
                        content=suggest_llms_txt(origin=origin, sample_tools=sample_links),
                    )
                )

        db_ops, remediation_proposals, artifact_paths_by_issue = self._build_toolbox24_migration_ops(
            audit_id=audit_id,
            page_url=page_url,
            issues=issues,
            selected_issue_ids=selected_issue_set,
            migrations_dir=self._settings.site_migrations_dir,
            audit_type=audit_type,
            geo_breakdown=geo_breakdown,
        )
        if emit_db_migrations and not patch_operations:
            operations.extend(db_ops)

        if not operations:
            return {
                "audit_id": audit_id,
                "dry_run": dry_run,
                "patch_result": None,
                "operations": [],
                "remediation_proposals": remediation_proposals,
                "message": (
                    "No file operations generated; inspect remediation_proposals or pass explicit patch_operations."
                ),
            }

        # Preserve unconfigured dry-run preview capability (e.g. when OAS_REPO_PATH is empty)
        if dry_run and not patch_operations and (
            self._settings.repo_path is None or not self._settings.repo_path.exists()
        ):
            return {
                "audit_id": audit_id,
                "dry_run": True,
                "patch_result": None,
                "operations": [op.model_dump() for op in operations],
                "remediation_proposals": remediation_proposals,
                "message": (
                    "OAS_REPO_PATH is not configured; returning preview of synthesized SQL/JSON and root operations."
                ),
            }

        slug = (
            "sitemap_parity"
            if audit_type == "sitemap_parity"
            else (urlparse(page_url).path.strip("/") or "home")
        )
        bug_report_id = next(
            (int(i["bug_report_id"]) for i in issues if i.get("bug_report_id") is not None),
            None,
        )
        plan = PatchPlan(
            title=f"fix(seo): remediate audit #{audit_id} for {slug}",
            description=(
                f"Automated claude-seo v2.5.0 remediation for {page_url}.\n\n"
                f"- Overall score: {audit['overall_score']} | GEO score: {audit['geo_score']}\n"
                f"- Operations: {len(operations)} file change(s)"
            ),
            branch_name=branch_name or f"seo/audit-{audit_id}",
            change_type="seo_audit",
            affected_urls=[page_url],
            operations=operations,
            bug_report_id=bug_report_id,
        )
        pr_res = await self._updater.apply_patch_plan(
            plan,
            dry_run=dry_run,
            bug_report_id=bug_report_id,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        pr_id = pr_res.get("codebase_pr_id")
        created_goal: dict[str, Any] | None = None
        lift_row: dict[str, Any] | None = None

        if not dry_run and pr_id is not None:
            pr_id_int = int(pr_id)
            norm_page = normalize_audit_url(page_url)
            async with self._uow_factory() as uow:
                await uow.seo_audits.link_pr(
                    audit_id,
                    pr_id_int,
                    artifact_paths_by_issue_id=artifact_paths_by_issue or None,
                )
                opp = await uow.analytics.get_opportunity_for_url(norm_page)
                await uow.commit()

            opp_type = "seo_audit"
            if opp:
                if opp.get("is_striking_distance"):
                    opp_type = "striking_distance"
                elif opp.get("is_low_ctr"):
                    opp_type = "low_ctr"

            # Item 12: Auto-create codebase_pr GrowthGoal for striking-distance or low-CTR pages
            if opp and (opp.get("is_striking_distance") or opp.get("is_low_ctr")) and self._goals is not None:
                today_local = self._goals._today_local()  # noqa: SLF001
                created_goal = await self._goals.create_goal(
                    title=f"Merge SEO PR #{pr_res.get('pr_number', pr_id_int)} for {slug}",
                    description=(
                        f"Closed-loop SEO lift goal ({opp_type}) for {norm_page}. "
                        f"Pre-PR pos={opp.get('gsc_position')}, CTR={opp.get('gsc_ctr')}, impr={opp.get('gsc_impressions')}."
                    ),
                    cadence=GoalCadence.MILESTONE,
                    goal_type=GoalType.CODEBASE_PR,
                    target_value=1.0,
                    unit="pr",
                    period_start=today_local,
                    period_end=today_local + timedelta(days=28),
                    linked_entity_type="codebase_pr",
                    linked_entity_id=pr_id_int,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
                async with self._uow_factory() as uow:
                    pr_existing = await uow.prs.get_by_id(pr_id_int)
                    if pr_existing is not None:
                        await uow.prs.upsert_pr(
                            repo=str(pr_existing["repo"]),
                            pr_number=int(pr_existing["pr_number"]),
                            title=str(pr_existing["title"]),
                            branch_name=str(pr_existing["branch_name"]),
                            status=str(pr_existing["status"]),
                            github_url=str(pr_existing["github_url"]),
                            source=str(pr_existing["source"]),
                            linked_goal_id=int(created_goal["id"]),
                        )
                    await uow.commit()

            # Always track post-merge lift for any audited page PR
            async with self._uow_factory() as uow:
                lift_row = await uow.pr_lift.create_or_get(
                    codebase_pr_id=pr_id_int,
                    page_url=norm_page,
                    seo_audit_id=audit_id,
                    goal_id=int(created_goal["id"]) if created_goal else None,
                    opportunity_type=opp_type,
                )
                await uow.commit()

        return {
            "audit_id": audit_id,
            "dry_run": dry_run,
            "patch_result": pr_res,
            "operations": [op.model_dump() for op in operations],
            "remediation_proposals": remediation_proposals,
            "goal": created_goal,
            "pr_lift": lift_row,
        }
