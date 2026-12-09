"""Unit tests for shared URL canonicalization and pre-flight draft content linting."""

from __future__ import annotations

from oas.domain.draft_linter import lint_draft_content
from oas.domain.urls import (
    canonical_domain,
    canonical_url_key,
    clean_url,
    compute_prospect_canonical_key,
)


def test_url_canonicalization_normalizes_scheme_www_and_tracking_params() -> None:
    assert canonical_domain("https://www.Sub.Example.COM:8443/path") == "sub.example.com"
    assert canonical_domain("example.org/") == "example.org"

    u1 = "http://www.Partner-Site.com/resources/?utm_source=x&b=2&utm_medium=cpc&a=1#frag"
    u2 = "https://partner-site.com/resources?a=1&b=2&fbclid=abc"
    assert clean_url(u1) == "http://www.partner-site.com/resources?a=1&b=2"
    assert clean_url(u2) == "https://partner-site.com/resources?a=1&b=2"
    assert canonical_url_key(u1) == canonical_url_key(u2)
    assert compute_prospect_canonical_key(u1, None) == compute_prospect_canonical_key(u2, None)
    assert compute_prospect_canonical_key(u1, "https://dead.org/a/?utm_campaign=1") == (
        compute_prospect_canonical_key(u2, "http://www.dead.org/a")
    )


def test_draft_linter_rules_and_broken_link_blocking() -> None:
    # Clean draft omitting raw {{UNSUBSCRIBE_URL}} (since OutreachService appends /u/{token}) passes
    clean_res = lint_draft_content(
        subject="Quick note on your engineering resources page",
        body_text=(
            "Hi Alex,\n\nI noticed a broken converter link on your engineering guide "
            "and thought our free ad-free replacement at https://toolbox24.org/torque-converter "
            "might save your visitors a click. No pressure at all — thanks for maintaining such a helpful page!"
        ),
        suggested_tool_url="https://toolbox24.org/torque-converter",
        link_reachable=True,
        link_status_code=200,
    )
    assert clean_res["blocking_errors"] == 0
    assert clean_res["warnings"] == []

    # Broken replacement link, unrendered template, and spam phrasing
    bad_res = lint_draft_content(
        subject="ACT NOW 100% FREE {{ missing_var }}",
        body_text="Visit https://bit.ly/test UNSUBSCRIBE_URL right now for guaranteed winner results!!!",
        suggested_tool_url="https://toolbox24.org/missing",
        link_reachable=False,
        link_status_code=404,
    )
    codes = {w["code"]: w["severity"] for w in bad_res["warnings"]}
    assert codes["BROKEN_REPLACEMENT_LINK"] == "error"
    assert codes["UNRENDERED_PLACEHOLDER"] == "error"
    assert codes["MALFORMED_UNSUBSCRIBE_PLACEHOLDER"] == "error"
    assert codes["URL_SHORTENER_DETECTED"] == "warning"
    assert codes["SPAM_TRIGGER_PHRASES"] == "warning"
    assert bad_res["blocking_errors"] == 3
