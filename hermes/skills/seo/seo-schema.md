# Schema.org Structured Data Skill — claude-seo v2.5.0

## Core Tool Page Schema
Prefer `WebApplication` / `SoftwareApplication` paired with `Organization` and `BreadcrumbList` in valid JSON-LD.

## v2.5.0 Policy Updates
- **`FAQPage` Retired (May 2026):** Flag `FAQPage` only as an **informational** note unless on a government/health authority site; keep clear visible Q&A HTML sections for AI answer extraction.
- **`HowTo` Deprecated:** Treat as **informational**; retain step-by-step HTML headings and lists.
- **PHP Template Safety:** Never validate JSON-LD blocks containing `<?` / `<?= ... ?>` PHP tags with raw `json.loads()`; run `php -l` when editing shared `.php` views and validate only static JSON-LD blocks.
