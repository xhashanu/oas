"""Async HTTP client for ToolBox24 Admin API (tools, disciplines, seo-hubs, orchestrate)."""

from __future__ import annotations

from typing import Any

import httpx

from oas.domain.errors import IntegrationError, NotFoundError, ValidationError
from oas.observability import get_logger

logger = get_logger(__name__)


class Toolbox24AdminApiClient:
    """Bearer-authenticated client for ToolBox24's expanded /admin-api/* surface."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = (api_key or "").strip() or None
        self._timeout = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._base_url)

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise ValidationError(
                "TOOLBOX24_ADMIN_API_KEY_MISSING",
                "TOOLBOX24_ADMIN_API_KEY is not configured in OAS settings.",
                status_code=400,
            )
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}/admin-api/{path.lstrip('/')}"
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            resp = await client.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
            )

        if resp.status_code == 404:
            raise NotFoundError("TOOLBOX24_RESOURCE_NOT_FOUND", f"Resource not found at {url}")
        if resp.status_code >= 400:
            detail = resp.text[:400]
            raise IntegrationError(
                "TOOLBOX24_API_ERROR",
                f"ToolBox24 Admin API {method} {path} failed with HTTP {resp.status_code}: {detail}",
                status_code=502 if resp.status_code >= 500 else resp.status_code,
            )

        data = resp.json() if resp.content else {}
        return data if isinstance(data, dict) else {"data": data}

    async def list_tools(
        self,
        *,
        category_slug: str | None = None,
        is_enabled: bool | None = None,
        q: str | None = None,
        page: int = 1,
        results_per_page: int = 50,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "results_per_page": results_per_page}
        if category_slug:
            params["category_slug"] = category_slug
        if is_enabled is not None:
            params["is_enabled"] = 1 if is_enabled else 0
        if q:
            params["search"] = q
        return await self._request("GET", "tools", params=params)

    async def get_tool(self, identifier: str, *, language: str = "english") -> dict[str, Any]:
        return await self._request("GET", f"tools/{identifier}", params={"language": language})

    async def update_tool(self, identifier: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", f"tools/{identifier}", json_body=payload)

    async def ping_tool(self, identifier: str) -> dict[str, Any]:
        return await self._request("POST", f"tools/{identifier}/ping")

    async def list_disciplines(self, *, language: str = "english") -> dict[str, Any]:
        return await self._request("GET", "disciplines", params={"language": language})

    async def get_discipline(self, slug: str, *, language: str = "english") -> dict[str, Any]:
        return await self._request("GET", f"disciplines/{slug}", params={"language": language})

    async def update_discipline(self, slug: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", f"disciplines/{slug}", json_body=payload)

    async def list_seo_hubs(self, *, page: int = 1, results_per_page: int = 50) -> dict[str, Any]:
        return await self._request("GET", "seo-hubs", params={"page": page, "results_per_page": results_per_page})

    async def get_seo_hub(self, hub_key: str, *, language: str = "english") -> dict[str, Any]:
        return await self._request("GET", f"seo-hubs/{hub_key}", params={"language": language})

    async def upsert_seo_hub(self, hub_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = {"hub_key": hub_key, **payload}
        return await self._request("POST", f"seo-hubs/{hub_key}", json_body=body)

    async def validate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "orchestrate/validate", json_body=payload)

    async def apply_batch(
        self,
        items: list[dict[str, Any]],
        *,
        dry_run: bool = False,
        ping_indexnow: bool = True,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "orchestrate/batch",
            json_body={
                "items": items,
                "dry_run": dry_run,
                "ping_indexnow": ping_indexnow,
            },
        )
