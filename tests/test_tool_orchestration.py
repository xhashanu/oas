"""Unit tests for ToolBox24 Admin API client, orchestration service, and scoped agent tools."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from oas.agents.tool_registry import AGENT_TOOL_REGISTRY
from oas.domain.errors import PolicyDeniedError, ValidationError
from oas.services.tool_orchestration_service import ToolPageOrchestrationService


def test_scoped_agent_tools_registered() -> None:
    atlas_names = {t.name for t in AGENT_TOOL_REGISTRY["atlas"]}
    quill_names = {t.name for t in AGENT_TOOL_REGISTRY["quill"]}
    sage_names = {t.name for t in AGENT_TOOL_REGISTRY["sage"]}

    assert "tb24_apply_orchestration_batch" in atlas_names
    assert "tb24_propose_tool_content" in quill_names
    assert {"tb24_inspect_tool", "tb24_inspect_discipline", "tb24_inspect_seo_hub"} <= sage_names


@pytest.mark.asyncio
async def test_propose_tool_update_validates_and_publishes() -> None:
    api = AsyncMock()
    api.validate_payload.return_value = {"data": {"valid": True, "errors": [], "warnings": []}}
    shared = AsyncMock()

    svc = ToolPageOrchestrationService(api_client=api, shared_context=shared)
    res = await svc.propose_tool_update(
        "celsius-to-fahrenheit",
        {"meta_description": "Convert Celsius to Fahrenheit accurately."},
    )

    assert res["requires_owner_approval"] is False
    api.validate_payload.assert_awaited_once()
    shared.publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_propose_tool_update_rejects_invalid_payload() -> None:
    api = AsyncMock()
    api.validate_payload.return_value = {
        "data": {"valid": False, "errors": ["Unresolved template placeholder detected"], "warnings": []}
    }
    shared = AsyncMock()

    svc = ToolPageOrchestrationService(api_client=api, shared_context=shared)
    with pytest.raises(ValidationError):
        await svc.propose_tool_update("celsius-to-fahrenheit", {"meta_title": "Hello {{unit}}"})


@pytest.mark.asyncio
async def test_apply_tool_update_gates_high_impact_fields() -> None:
    api = AsyncMock()
    api.validate_payload.return_value = {"data": {"valid": True, "errors": [], "warnings": []}}
    api.update_tool.return_value = {"data": {"id": 1, "tool_slug": "celsius-to-fahrenheit"}}
    shared = AsyncMock()

    svc = ToolPageOrchestrationService(api_client=api, shared_context=shared)

    with pytest.raises(PolicyDeniedError):
        await svc.apply_tool_update("celsius-to-fahrenheit", {"is_enabled": False}, owner_approved=False)

    res: dict[str, Any] = await svc.apply_tool_update(
        "celsius-to-fahrenheit",
        {"is_enabled": True},
        owner_approved=True,
    )
    assert res["data"]["tool_slug"] == "celsius-to-fahrenheit"
    api.update_tool.assert_awaited_once()
