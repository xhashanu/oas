"""Repository for persisted SEO & 5-Pillar GEO audit runs and granular issues."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select, update

from oas.db.models import SeoAudit, SeoAuditIssue
from oas.db.repositories.base import BaseRepository


def _audit_model_to_dict(row: SeoAudit, issues: list[SeoAuditIssue] | None = None) -> dict[str, Any]:
    def _load_json_dict(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        except ValueError:
            return {}

    geo_breakdown = _load_json_dict(row.geo_breakdown_json)
    cwv_payload = _load_json_dict(getattr(row, "cwv_json", None))
    spa_hydration = _load_json_dict(getattr(row, "spa_hydration_json", None))
    detected_schemas: list[str] = []
    if row.detected_schemas_json:
        try:
            loaded_list = json.loads(row.detected_schemas_json)
            if isinstance(loaded_list, list):
                detected_schemas = [str(x) for x in loaded_list]
        except ValueError:
            detected_schemas = []

    out: dict[str, Any] = {
        "id": row.id,
        "audit_type": getattr(row, "audit_type", "page") or "page",
        "page_url": row.page_url,
        "http_status": row.http_status,
        "canonical_url": row.canonical_url,
        "is_noindex": row.is_noindex,
        "overall_score": row.overall_score,
        "technical_score": row.technical_score,
        "onpage_score": row.onpage_score,
        "schema_score": row.schema_score,
        "geo_score": row.geo_score,
        "cwv_lcp_ms": getattr(row, "cwv_lcp_ms", None),
        "cwv_inp_ms": getattr(row, "cwv_inp_ms", None),
        "cwv_cls": getattr(row, "cwv_cls", None),
        "cwv_performance_score": getattr(row, "cwv_performance_score", None),
        "cwv_source": getattr(row, "cwv_source", None),
        "cwv_json": cwv_payload,
        "spa_hydration_json": spa_hydration,
        "geo_breakdown": geo_breakdown,
        "detected_schemas": detected_schemas,
        "issues_count_critical": row.issues_count_critical,
        "issues_count_high": row.issues_count_high,
        "linked_pr_id": row.linked_pr_id,
        "audited_at": row.audited_at,
    }
    if issues is not None:
        out["issues"] = [_issue_model_to_dict(i) for i in issues]
    return out


def _issue_model_to_dict(issue: SeoAuditIssue) -> dict[str, Any]:
    return {
        "id": issue.id,
        "audit_id": issue.audit_id,
        "category": issue.category,
        "rule_id": issue.rule_id,
        "severity": issue.severity,
        "title": issue.title,
        "evidence": issue.evidence,
        "recommended_fix": issue.recommended_fix,
        "auto_fixable": issue.auto_fixable,
        "status": issue.status,
        "bug_report_id": issue.bug_report_id,
        "remediation_artifact_path": getattr(issue, "remediation_artifact_path", None),
        "created_at": issue.created_at,
    }


class SeoAuditRepository(BaseRepository):
    """CRUD and aggregation helpers for SeoAudit and SeoAuditIssue records."""

    async def create_audit_with_issues(
        self,
        audit: SeoAudit,
        issues: list[SeoAuditIssue],
    ) -> dict[str, Any]:
        """Persist SeoAudit row and child SeoAuditIssue rows in one transaction."""
        self.session.add(audit)
        await self.session.flush()
        for issue in issues:
            issue.audit_id = audit.id
            self.session.add(issue)
        await self.session.flush()
        return _audit_model_to_dict(audit, issues=issues)

    async def get_by_id(self, audit_id: int) -> dict[str, Any] | None:
        res = await self.session.execute(select(SeoAudit).where(SeoAudit.id == audit_id))
        audit = res.scalar_one_or_none()
        if audit is None:
            return None
        issues_res = await self.session.execute(
            select(SeoAuditIssue)
            .where(SeoAuditIssue.audit_id == audit_id)
            .order_by(SeoAuditIssue.id.asc())
        )
        return _audit_model_to_dict(audit, issues=list(issues_res.scalars().all()))

    async def get_latest_for_url(self, page_url: str) -> dict[str, Any] | None:
        res = await self.session.execute(
            select(SeoAudit)
            .where(SeoAudit.page_url == page_url)
            .order_by(SeoAudit.audited_at.desc(), SeoAudit.id.desc())
            .limit(1)
        )
        audit = res.scalar_one_or_none()
        if audit is None:
            return None
        issues_res = await self.session.execute(
            select(SeoAuditIssue)
            .where(SeoAuditIssue.audit_id == audit.id)
            .order_by(SeoAuditIssue.id.asc())
        )
        return _audit_model_to_dict(audit, issues=list(issues_res.scalars().all()))

    async def list_filtered(
        self,
        *,
        audit_type: str | None = None,
        min_overall: int | None = None,
        max_overall: int | None = None,
        has_critical: bool | None = None,
        page_url_substr: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        stmt = select(SeoAudit)
        if audit_type and audit_type != "all":
            stmt = stmt.where(SeoAudit.audit_type == audit_type)
        if min_overall is not None:
            stmt = stmt.where(SeoAudit.overall_score >= min_overall)
        if max_overall is not None:
            stmt = stmt.where(SeoAudit.overall_score <= max_overall)
        if has_critical is True:
            stmt = stmt.where(SeoAudit.issues_count_critical > 0)
        elif has_critical is False:
            stmt = stmt.where(SeoAudit.issues_count_critical == 0)
        if page_url_substr:
            stmt = stmt.where(SeoAudit.page_url.contains(page_url_substr))
        stmt = (
            stmt.order_by(SeoAudit.audited_at.desc(), SeoAudit.id.desc())
            .limit(limit)
            .offset(offset)
        )
        res = await self.session.execute(stmt)
        audits = list(res.scalars().all())
        return [_audit_model_to_dict(row) for row in audits]

    async def link_pr(
        self,
        audit_id: int,
        pr_id: int,
        *,
        artifact_paths_by_issue_id: dict[int, str] | None = None,
    ) -> dict[str, Any] | None:
        await self.session.execute(
            update(SeoAudit).where(SeoAudit.id == audit_id).values(linked_pr_id=pr_id)
        )
        if artifact_paths_by_issue_id:
            for iss_id, path_str in artifact_paths_by_issue_id.items():
                await self.session.execute(
                    update(SeoAuditIssue)
                    .where(SeoAuditIssue.id == iss_id, SeoAuditIssue.audit_id == audit_id)
                    .values(status="pr_opened", remediation_artifact_path=path_str)
                )
        await self.session.execute(
            update(SeoAuditIssue)
            .where(SeoAuditIssue.audit_id == audit_id, SeoAuditIssue.auto_fixable.is_(True))
            .values(status="pr_opened")
        )
        await self.session.flush()
        return await self.get_by_id(audit_id)

    async def list_urls_for_pr(self, pr_id: int) -> list[tuple[int, str]]:
        stmt = select(SeoAudit.id, SeoAudit.page_url).where(SeoAudit.linked_pr_id == pr_id)
        rows = (await self.session.execute(stmt)).all()
        return [(int(r[0]), str(r[1])) for r in rows]

    async def summary_stats(self) -> dict[str, Any]:
        stmt = select(
            func.count(SeoAudit.id).label("total_audits"),
            func.avg(SeoAudit.overall_score).label("avg_overall_score"),
            func.avg(SeoAudit.geo_score).label("avg_geo_score"),
            func.sum(SeoAudit.issues_count_critical).label("total_critical"),
            func.sum(SeoAudit.issues_count_high).label("total_high"),
        )
        row = await self.fetch_one_mapping(stmt)
        if row is None or not row["total_audits"]:
            return {
                "total_audits": 0,
                "avg_overall_score": 0.0,
                "avg_geo_score": 0.0,
                "total_critical": 0,
                "total_high": 0,
            }
        return {
            "total_audits": int(row["total_audits"] or 0),
            "avg_overall_score": round(float(row["avg_overall_score"] or 0.0), 1),
            "avg_geo_score": round(float(row["avg_geo_score"] or 0.0), 1),
            "total_critical": int(row["total_critical"] or 0),
            "total_high": int(row["total_high"] or 0),
        }
