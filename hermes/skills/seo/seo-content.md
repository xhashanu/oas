# Content & On-Page Optimization Skill — toolbox24.org

## On-Page Targets
- `<title>`: 30–65 characters matching primary tool/unit intent.
- `<meta name="description">`: 70–160 characters highlighting ISO/SI accuracy and supported units.
- **Visible Depth:** Target >= 250 words covering conversion formula, edge cases, worked examples, and a quick-reference unit table.

## AltumCode 66toolkit DB/PHP Architecture
`toolbox24.org` serves tool pages from MariaDB (`tools_registry`, `tools_content_custom`) and shared PHP templates — **never guess static `tool.html` filenames**.
Use `seo_audit_propose_pr(dry_run=true)` to inspect generated remediation payloads or pass explicit `patch_operations` against verified shared PHP templates / root files (`robots.txt`, `llms.txt`).
