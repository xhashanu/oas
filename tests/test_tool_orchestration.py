"""Unit tests for ToolBox24 Admin API client, orchestration service, and scoped agent tools."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from oas.agents.tool_registry import AGENT_TOOL_REGISTRY
from oas.domain.errors import PolicyDeniedError, ValidationError
from oas.infra.site_adapters.toolbox24_api import Toolbox24AdminApiClient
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


@pytest.mark.asyncio
async def test_toolbox24_api_client_contract_paths() -> None:
    client = Toolbox24AdminApiClient(base_url="https://toolbox24.org", api_key="secret-key")
    with respx.mock(base_url="https://toolbox24.org") as mock:
        mock.get("/admin-api/tools").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/admin-api/tools/celsius-to-fahrenheit").mock(
            return_value=httpx.Response(200, json={"data": {"tool_slug": "celsius-to-fahrenheit"}})
        )
        mock.post("/admin-api/tools/celsius-to-fahrenheit").mock(
            return_value=httpx.Response(200, json={"data": {"tool_slug": "celsius-to-fahrenheit"}})
        )
        mock.post("/admin-api/tools/celsius-to-fahrenheit/ping").mock(
            return_value=httpx.Response(200, json={"data": {"cache_rewarmed": True}})
        )
        mock.get("/admin-api/disciplines/mechanics-metrology").mock(
            return_value=httpx.Response(200, json={"data": {"slug": "mechanics-metrology"}})
        )
        mock.post("/admin-api/disciplines/mechanics-metrology").mock(
            return_value=httpx.Response(200, json={"data": {"slug": "mechanics-metrology"}})
        )
        mock.get("/admin-api/seo-hubs/temperature").mock(
            return_value=httpx.Response(200, json={"data": {"hub_key": "temperature"}})
        )
        mock.post("/admin-api/seo-hubs/temperature").mock(
            return_value=httpx.Response(200, json={"data": {"hub_key": "temperature"}})
        )
        mock.post("/admin-api/orchestrate/validate").mock(
            return_value=httpx.Response(200, json={"data": {"valid": True}})
        )
        mock.post("/admin-api/orchestrate/batch").mock(
            return_value=httpx.Response(200, json={"data": {"processed": 1}})
        )

        assert "data" in await client.list_tools(category_slug="temperature", is_enabled=True, q="celsius")
        assert (await client.get_tool("celsius-to-fahrenheit"))["data"]["tool_slug"] == "celsius-to-fahrenheit"
        assert (await client.update_tool("celsius-to-fahrenheit", {"meta_title": "Test"}))["data"]["tool_slug"] == "celsius-to-fahrenheit"
        assert (await client.ping_tool("celsius-to-fahrenheit"))["data"]["cache_rewarmed"] is True
        assert (await client.get_discipline("mechanics-metrology"))["data"]["slug"] == "mechanics-metrology"
        assert (await client.update_discipline("mechanics-metrology", {"title": "Mechanics"}))["data"]["slug"] == "mechanics-metrology"
        assert (await client.get_seo_hub("temperature"))["data"]["hub_key"] == "temperature"
        assert (await client.upsert_seo_hub("temperature", {"title": "Temp"}))["data"]["hub_key"] == "temperature"
        assert (await client.validate_payload({"meta_title": "Ok"}))["data"]["valid"] is True
        assert (await client.apply_batch([{"kind": "tool", "target": "celsius-to-fahrenheit", "data": {}}], dry_run=True))["data"]["processed"] == 1
