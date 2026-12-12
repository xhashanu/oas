"""Coordinated AI Orchestration service for ToolBox24 tool pages, disciplines, and hubs."""

from __future__ import annotations

import json
from typing import Any

from oas.domain.errors import PolicyDeniedError, ValidationError
from oas.infra.site_adapters.toolbox24_api import Toolbox24AdminApiClient
from oas.observability import get_logger
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_HIGH_IMPACT_TOOL_FIELDS = frozenset({"is_enabled", "is_indexable", "plan_requirement", "custom_js"})


class ToolPageOrchestrationService:
    """Validates, diffs, gates, and applies coordinated AI updates to ToolBox24."""

    def __init__(
        self,
        *,
        api_client: Toolbox24AdminApiClient,
        shared_context: SharedContextService,
    ) -> None:
        self._api = api_client
        self._shared_context = shared_context

    async def inspect_tool(self, identifier: str, *, language: str = "english") -> dict[str, Any]:
        return await self._api.get_tool(identifier, language=language)

    async def inspect_discipline(self, slug: str, *, language: str = "english") -> dict[str, Any]:
        return await self._api.get_discipline(slug, language=language)

    async def inspect_seo_hub(self, hub_key: str, *, language: str = "english") -> dict[str, Any]:
        return await self._api.get_seo_hub(hub_key, language=language)

    async def propose_tool_update(
        self,
        identifier: str,
        payload: dict[str, Any],
        *,
        language: str = "english",
        proposed_by: str = "quill",
    ) -> dict[str, Any]:
        """Run dry-run scientific/dimensional validation and publish diff to Shared Context."""
        validation = await self._api.validate_payload(payload)
        val_data = validation.get("data", validation)
        if not val_data.get("valid", False):
            raise ValidationError(
                "SCIENTIFIC_INTEGRITY_FAILED",
                f"Validation failed for {identifier}: {val_data.get('errors')}",
                status_code=400,
            )

        high_impact = sorted(k for k in payload if k in _HIGH_IMPACT_TOOL_FIELDS)
        await self._shared_context.publish(
            agent_slug=proposed_by,
            category="tool_orchestration_proposal",
            summary=f"Proposed update for tool '{identifier}' ({language}); high_impact={high_impact}",
            payload={
                "identifier": identifier,
                "language": language,
                "payload": payload,
                "warnings": val_data.get("warnings", []),
                "requires_owner_approval": bool(high_impact),
            },
            importance=8 if high_impact else 5,
        )

        return {
            "identifier": identifier,
            "language": language,
            "validation": val_data,
            "requires_owner_approval": bool(high_impact),
            "high_impact_fields": high_impact,
        }

    async def apply_tool_update(
        self,
        identifier: str,
        payload: dict[str, Any],
        *,
        owner_approved: bool = False,
        actor: str = "atlas",
    ) -> dict[str, Any]:
        """Validate and apply update to ToolBox24 Admin API, gating high-impact fields."""
        high_impact = sorted(k for k in payload if k in _HIGH_IMPACT_TOOL_FIELDS)
        if high_impact and not owner_approved:
            raise PolicyDeniedError(
                "OWNER_APPROVAL_REQUIRED",
                f"High-impact tool fields {high_impact} require explicit owner_approved=True.",
                status_code=403,
            )

        validation = await self._api.validate_payload(payload)
        val_data = validation.get("data", validation)
        if not val_data.get("valid", False):
            raise ValidationError(
                "SCIENTIFIC_INTEGRITY_FAILED",
                f"Validation failed for {identifier}: {val_data.get('errors')}",
                status_code=400,
            )

        result = await self._api.update_tool(identifier, payload)
        await self._shared_context.publish(
            agent_slug=actor,
            category="tool_orchestration_applied",
            summary=f"Applied update to tool '{identifier}' ({', '.join(sorted(payload.keys()))})",
            payload={"identifier": identifier, "fields": sorted(payload.keys())},
            importance=6,
        )
        return result

    async def apply_batch(
        self,
        items: list[dict[str, Any]],
        *,
        dry_run: bool = True,
        ping_indexnow: bool = True,
        owner_approved: bool = False,
        actor: str = "atlas",
    ) -> dict[str, Any]:
        if not dry_run and not owner_approved:
            for item in items:
                data = item.get("data") or {}
                if any(k in _HIGH_IMPACT_TOOL_FIELDS for k in data):
                    raise PolicyDeniedError(
                        "OWNER_APPROVAL_REQUIRED",
                        "Batch contains high-impact tool fields requiring owner_approved=True.",
                        status_code=403,
                    )

        res = await self._api.apply_batch(items, dry_run=dry_run, ping_indexnow=ping_indexnow)
        if not dry_run:
            await self._shared_context.publish(
                agent_slug=actor,
                category="tool_orchestration_batch",
                summary=f"Applied orchestration batch ({len(items)} items, ping_indexnow={ping_indexnow})",
                payload={"count": len(items), "summary": json.dumps(res)[:500]},
                importance=7,
            )
        return res
