"""Pure deterministic draft quality, spam-trigger, and placeholder pre-flight linter."""

from __future__ import annotations

import re
from typing import Any

UNSUBSCRIBE_PLACEHOLDER = "{{UNSUBSCRIBE_URL}}"

_URL_RE = re.compile(r"https?://[^\s<>)\]]+", re.IGNORECASE)
_JINJA_EXPR_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_BROKEN_UNSUB_RE = re.compile(r"UNSUBSCRIBE_URL", re.IGNORECASE)
_SPAM_PHRASE_RE = re.compile(
    r"\b(?:100%\s*free|act\s+now|buy\s+now|click\s+here|double\s+your|"
    r"guaranteed|limited\s+time\s+offer|no\s+obligation|risk[\s-]?free|"
    r"urgent\s+response|winner|you\s+have\s+been\s+selected)\b",
    re.IGNORECASE,
)
_SHORTENER_RE = re.compile(
    r"https?://(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|ow\.ly|is\.gd|buff\.ly)/",
    re.IGNORECASE,
)
_ALL_CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
_ALLOWED_CAPS = frozenset({"HTTP", "HTTPS", "HTML", "JSON", "URL", "SEO", "GEO", "CTA", "ASAP", "RE", "USA", "UK", "ISO", "SI"})
# Matches explicit self-ranking superlatives (#1 Toolbox24, ranked #1, self-published Top 10 (#1 Toolbox24)),
# while allowing neutral outreach referencing an editor's external "Top 10" or "Best free" listicle.
_SELF_RANKING_LISTICLE_RE = re.compile(
    r"(?:"
    r"#\s*1\s+(?:best\s+|free\s+)?toolbox24\b"
    r"|toolbox24(?:\.org)?\s+(?:is\s+|was\s+|got\s+)?(?:rated|ranked|voted|picked)\s+(?:#\s*1|number\s+1|top\s+1)\b"
    r"|\bbest\s+#\s*1\b"
    r"|(?:^|\n)\s*(?:#+\s*)?(?:top|best)\s+\d{1,2}\s+[^\n]{0,80}(?:\(\s*#\s*1\s*toolbox24|#\s*1\s*:\s*toolbox24)"
    r")",
    re.IGNORECASE,
)


def has_self_ranking_listicle_spam(text: str) -> bool:
    """Return True if text asserts self-ranking '#1' / fake Top-10 listicle claims."""
    if not text:
        return False
    return bool(_SELF_RANKING_LISTICLE_RE.search(text))


def lint_draft_content(
    *,
    subject: str,
    body_text: str,
    suggested_tool_url: str | None = None,
    link_reachable: bool | None = None,
    link_status_code: int | None = None,
    link_detail: str | None = None,
) -> dict[str, Any]:
    """
    Evaluate outreach draft quality, spam signals, placeholder integrity, and link status.

    Matches OutreachService's send-time footer behavior:
    - Accepts either ``{{UNSUBSCRIBE_URL}}`` or a concrete ``/u/`` path, and only flags
      malformed ``UNSUBSCRIBE_URL`` syntax or duplicate placeholders as errors.
    - Flags broken replacement links (``link_reachable is False``) with ``severity="error"``
      so Tier 2/3 auto-approval is strictly blocked.
    """
    warnings: list[dict[str, str]] = []
    subj = (subject or "").strip()
    body = (body_text or "").strip()

    if not subj:
        warnings.append(
            {"code": "EMPTY_SUBJECT", "severity": "error", "message": "Draft subject is empty."}
        )
    elif len(subj) > 140:
        warnings.append(
            {
                "code": "SUBJECT_TOO_LONG",
                "severity": "warning",
                "message": f"Subject length ({len(subj)} chars) exceeds recommended 140 chars.",
            }
        )

    # Unsubscribe placeholder integrity (aligned with OutreachService Phase 2 injection)
    unsub_count = body.count(UNSUBSCRIBE_PLACEHOLDER)
    if unsub_count > 1:
        warnings.append(
            {
                "code": "DUPLICATE_UNSUBSCRIBE_PLACEHOLDER",
                "severity": "warning",
                "message": f"Body contains {unsub_count} copies of {UNSUBSCRIBE_PLACEHOLDER}.",
            }
        )
    elif _BROKEN_UNSUB_RE.search(body) and unsub_count == 0:
        warnings.append(
            {
                "code": "MALFORMED_UNSUBSCRIBE_PLACEHOLDER",
                "severity": "error",
                "message": "Found UNSUBSCRIBE_URL text without exact {{UNSUBSCRIBE_URL}} braces.",
            }
        )

    # Unrendered Jinja tokens anywhere in subject or body (excluding exact {{UNSUBSCRIBE_URL}})
    for field_name, content in (("subject", subj), ("body", body)):
        for match in _JINJA_EXPR_RE.finditer(content):
            token = match.group(0).strip()
            if token != UNSUBSCRIBE_PLACEHOLDER:
                warnings.append(
                    {
                        "code": "UNRENDERED_PLACEHOLDER",
                        "severity": "error",
                        "message": f"Unrendered template token '{token}' found in {field_name}.",
                    }
                )
                break

    # Word count check (exclude unsubscribe line for cleaner signal)
    words = [w for w in re.split(r"\s+", body) if w and w != UNSUBSCRIBE_PLACEHOLDER]
    word_count = len(words)
    if word_count < 20:
        warnings.append(
            {
                "code": "BODY_TOO_SHORT",
                "severity": "warning",
                "message": f"Draft body is very short ({word_count} words; recommended 25–200).",
            }
        )
    elif word_count > 220:
        warnings.append(
            {
                "code": "BODY_TOO_LONG",
                "severity": "warning",
                "message": f"Draft body is long ({word_count} words; recommended <= 220 for cold outreach).",
            }
        )

    # Outbound link count & URL shortener check
    urls = _URL_RE.findall(body)
    link_count = len(urls)
    if link_count > 4:
        warnings.append(
            {
                "code": "EXCESSIVE_LINKS",
                "severity": "warning",
                "message": f"Draft contains {link_count} URLs (keep <= 4 to avoid spam filters).",
            }
        )
    if _SHORTENER_RE.search(body):
        warnings.append(
            {
                "code": "URL_SHORTENER_DETECTED",
                "severity": "warning",
                "message": "URL shortener detected; use full canonical destination URLs.",
            }
        )

    # Spam-trigger phrasing & punctuation checks
    combined = f"{subj}\n{body}"
    spam_matches = sorted({m.group(0).lower() for m in _SPAM_PHRASE_RE.finditer(combined)})
    if spam_matches:
        warnings.append(
            {
                "code": "SPAM_TRIGGER_PHRASES",
                "severity": "warning",
                "message": f"Spam-trigger phrasing detected: {', '.join(spam_matches[:5])}.",
            }
        )
    if "!!!" in combined or "$$$" in combined:
        warnings.append(
            {
                "code": "EXCESSIVE_PUNCTUATION",
                "severity": "warning",
                "message": "Repeated '!!!' or '$$$' punctuation hurts deliverability.",
            }
        )
    caps_words = [w for w in _ALL_CAPS_WORD_RE.findall(subj) if w not in _ALLOWED_CAPS]
    if caps_words:
        warnings.append(
            {
                "code": "ALL_CAPS_SUBJECT",
                "severity": "warning",
                "message": f"ALL-CAPS words in subject ({', '.join(caps_words[:3])}) increase spam score.",
            }
        )
    if has_self_ranking_listicle_spam(combined):
        warnings.append(
            {
                "code": "SELF_RANKING_LISTICLE_SPAM",
                "severity": "error",
                "message": "Self-ranking '#1' / fake Top-10 listicle claims violate September 2026 Spam Policy.",
            }
        )

    # Replacement link pre-flight result (severity="error" blocks Tier 2/3 auto-approval)
    if link_reachable is False:
        status_note = f"HTTP {link_status_code}" if link_status_code else (link_detail or "unreachable")
        warnings.append(
            {
                "code": "BROKEN_REPLACEMENT_LINK",
                "severity": "error",
                "message": f"Replacement tool URL ({suggested_tool_url or 'unknown'}) failed pre-flight check ({status_note}).",
            }
        )

    blocking_errors = sum(1 for w in warnings if w["severity"] == "error")
    return {
        "warnings": warnings,
        "blocking_errors": blocking_errors,
        "stats": {
            "word_count": word_count,
            "link_count": link_count,
            "replacement_url": suggested_tool_url,
            "replacement_reachable": link_reachable,
            "replacement_status_code": link_status_code,
        },
    }
