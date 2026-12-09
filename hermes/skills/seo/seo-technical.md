# Technical SEO Audit Skill — toolbox24.org Crawl Budget Boundary

## Top-500 Indexable Boundary
`toolbox24.org` intentionally keeps ~500 curated routes indexed (`tools_registry.is_indexable = 1`) while protecting crawl budget with `noindex` across 118,000+ long-tail routes:
- `noindex` **inside** the top-500 set (or homepage `/`): **Critical** (`TECH_ACCIDENTAL_NOINDEX`) -> opens `seo_audit` bug.
- `noindex` **outside** the top-500 set: **Info** (`TECH_INTENTIONAL_NOINDEX`) -> zero penalty, do not report as an error.

## Workflow
1. Run `seo_audit_run(url=...)` or batch via `seo_audit_run(limit=5)` (respects 24h `SyncGuard` cooldown; never pass `force=true`).
2. Inspect generated `seo_audit` bug reports via `bugs_list(source='seo_audit')`.
3. Preview fixes via `seo_audit_propose_pr(audit_id=..., dry_run=true)` before creating PRs (`dry_run=false`, respecting `max_pages_per_pr`).
