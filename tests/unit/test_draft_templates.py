"""Unit tests for null-safe Jinja2 draft templates and draft version superseding."""

from __future__ import annotations

from oas.config import Settings
from oas.container import ServiceContainer
from oas.services.draft_service import UNSUBSCRIBE_URL_PLACEHOLDER, render_draft_template


def test_render_draft_template_with_null_fields(test_settings: Settings) -> None:
    subject, body = render_draft_template(
        {
            "target_url": "https://physics.example.edu/links",
            "broken_url": None,
            "page_section": None,
            "page_title": None,
            "anchor_text": None,
            "contact_name": None,
            "suggested_tool_url": None,
        },
        step_number=1,
        settings=test_settings,
    )
    assert "None" not in subject
    assert "None" not in body
    assert "Hi there," in body
    assert UNSUBSCRIBE_URL_PLACEHOLDER in body


async def test_draft_regeneration_supersedes_previous_version(container: ServiceContainer) -> None:
    p = await container.prospects.create_prospect(
        target_url="https://math.example.edu/resources",
        contact_email="editor@math.example.edu",
        broken_url="https://dead.example.org/calc",
        suggested_tool_url="https://toolbox24.org/torque-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="c1",
    )
    d1 = await container.drafts.create_draft(
        prospect_id=p["id"],
        step_number=1,
        actor_id="mcp:hermes",
        actor_scope="agent:mcp",
        correlation_id="c2",
    )
    d2 = await container.drafts.create_draft(
        prospect_id=p["id"],
        step_number=1,
        custom_subject="Updated subject",
        custom_body="Updated body content",
        actor_id="mcp:hermes",
        actor_scope="agent:mcp",
        correlation_id="c3",
    )
    assert d1["version"] == 1
    assert d2["version"] == 2
    assert d2["is_active"] is True

    all_drafts, _ = await container.drafts.list_drafts(status="all", active_only=False)
    by_id = {d["id"]: d for d in all_drafts}
    assert by_id[d1["id"]]["status"] == "superseded"
    assert by_id[d1["id"]]["is_active"] is False
