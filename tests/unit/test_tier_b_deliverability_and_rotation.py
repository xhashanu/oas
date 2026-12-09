"""Unit tests for Tier B deliverability scoring, guardrails, A/B templates, and context catalog matching."""

from __future__ import annotations

import pytest

from oas.config import Settings
from oas.domain.enums import (
    AccountRole,
    AccountStatus,
    DraftStatus,
    EmailVerificationStatus,
)
from oas.domain.errors import ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.infra.email_verifier import compute_deliverability_score
from oas.infra.site_adapters.static_catalog import DEFAULT_CATALOG_ITEMS, rank_catalog_items
from oas.services.draft_service import available_template_variants, render_draft_template


def test_composite_deliverability_score_ranks_signals_accurately() -> None:
    mailto_gw = compute_deliverability_score(
        "alice.smith@mit.edu",
        status=EmailVerificationStatus.GUESS,
        contact_source="mailto",
        contact_confidence=0.95,
        contact_name="Alice Smith",
        mx_provider="google_workspace",
        is_catch_all=False,
        pattern_confidence=0.9,
    )
    pattern_gw = compute_deliverability_score(
        "alice.smith@mit.edu",
        status=EmailVerificationStatus.GUESS,
        contact_source="pattern_guess",
        contact_confidence=0.5,
        mx_provider="google_workspace",
        is_catch_all=None,
        pattern_confidence=0.5,
    )
    role_implicit = compute_deliverability_score(
        "info@small-blog.org",
        status=EmailVerificationStatus.GUESS,
        contact_source="role_fallback",
        contact_confidence=0.25,
        mx_provider="implicit_a",
        is_catch_all=None,
    )
    invalid_score = compute_deliverability_score(
        "alice@mit.edu",
        status=EmailVerificationStatus.INVALID,
        contact_source="mailto",
        contact_confidence=0.95,
        mx_provider="google_workspace",
    )

    assert mailto_gw >= 0.75
    assert pattern_gw < 0.70
    assert role_implicit < 0.35
    assert invalid_score == 0.0
    assert mailto_gw > pattern_gw > role_implicit > invalid_score


def test_guardrail_mailto_guess_policy_vs_pattern_guess() -> None:
    cfg_strict = RuntimeConfig(
        require_verified_to_send=True,
        allow_high_confidence_mailto_guess=False,
    )
    cfg_unblocked = RuntimeConfig(
        require_verified_to_send=True,
        allow_high_confidence_mailto_guess=True,
        min_guess_deliverability_score=0.75,
        allow_pattern_guess_send=False,
    )

    mailto_ctx = PolicyContext(
        account_role=AccountRole.OUTREACH,
        account_status=AccountStatus.ACTIVE,
        draft_status=DraftStatus.QUEUED_SEND,
        draft_approved_by="owner",
        email_verification_status=EmailVerificationStatus.GUESS,
        contact_source="mailto",
        contact_confidence=0.95,
        email_mx_provider="google_workspace",
        email_is_catch_all=False,
        deliverability_score=0.88,
    )
    pattern_ctx = PolicyContext(
        account_role=AccountRole.OUTREACH,
        account_status=AccountStatus.ACTIVE,
        draft_status=DraftStatus.QUEUED_SEND,
        draft_approved_by="owner",
        email_verification_status=EmailVerificationStatus.GUESS,
        contact_source="pattern_guess",
        contact_confidence=0.55,
        email_mx_provider="google_workspace",
        email_is_catch_all=False,
        deliverability_score=0.68,
    )

    # Strict mode blocks mailto guess
    assert GuardrailPolicyEngine.evaluate("outreach.send", mailto_ctx, cfg_strict).allowed is False

    # Policy-enabled mode allows high-confidence mailto on Google Workspace, still blocks pattern_guess
    ok = GuardrailPolicyEngine.evaluate("outreach.send", mailto_ctx, cfg_unblocked)
    assert ok.allowed is True

    denied_pattern = GuardrailPolicyEngine.evaluate("outreach.send", pattern_ctx, cfg_unblocked)
    assert denied_pattern.allowed is False
    assert denied_pattern.code == "EMAIL_NOT_VERIFIED"

    # Catch-all mailto guess still blocked unless verified or allow_risky_catchall
    catchall_ctx = mailto_ctx.model_copy(update={"email_is_catch_all": True})
    assert GuardrailPolicyEngine.evaluate("outreach.send", catchall_ctx, cfg_unblocked).allowed is False


def test_template_variants_and_discovery_mode_rendering(test_settings: Settings) -> None:
    variants = available_template_variants()
    assert set(variants) == {"concise_nudge", "default", "value_first"}

    prospect = {
        "target_url": "https://eng.example.edu/resources",
        "broken_url": "https://dead.example.org/torque",
        "page_section": "Mechanics",
        "page_title": "Engineering Calculators",
        "anchor_text": "torque converter",
        "contact_name": "Jordan",
        "suggested_tool_url": "https://toolbox24.org/torque-converter",
        "discovery_mode": "broken_link",
    }
    bodies = set()
    for v in variants:
        subj, body = render_draft_template(
            prospect, step_number=1, settings=test_settings, template_variant=v
        )
        assert subj
        assert "{{UNSUBSCRIBE_URL}}" in body
        bodies.add(body)
    assert len(bodies) == 3

    # Brand mention mode uses non-broken-link copy
    bm_subj, bm_body = render_draft_template(
        {**prospect, "broken_url": None, "discovery_mode": "brand_mention"},
        step_number=1,
        settings=test_settings,
        template_variant="default",
    )
    assert "mentioning" in bm_subj.lower()
    assert "broken" not in bm_body.lower()

    with pytest.raises(ValidationError):
        render_draft_template(prospect, step_number=1, settings=test_settings, template_variant="nope")


def test_catalog_context_search_uses_page_title_and_paragraph_and_indexable_boost() -> None:
    items = [
        *DEFAULT_CATALOG_ITEMS,
        {"slug": "torque-nonindexable", "title": "Torque Helper", "tags": ["torque"], "is_indexable": False},
        {"slug": "torque-canonical", "title": "Torque Helper", "tags": ["torque"], "is_indexable": True},
    ]
    # Matches via page_title + context_text even with no anchor_text or broken_url
    matches = rank_catalog_items(
        items,
        base_url="https://toolbox24.org",
        anchor_text=None,
        page_section="Fluid Mechanics",
        broken_url=None,
        page_title="Thermodynamics and Pressure Lab",
        context_text="Convert pascal to psi and bar using standard SI units.",
        limit=3,
    )
    assert matches
    assert matches[0].slug == "pressure-converter"

    # Indexable route wins tie over non-indexable duplicate
    tie_matches = rank_catalog_items(
        items,
        base_url="https://toolbox24.org",
        anchor_text="Torque Helper",
        page_section=None,
        broken_url=None,
        limit=2,
    )
    assert tie_matches[0].slug == "torque-canonical"
