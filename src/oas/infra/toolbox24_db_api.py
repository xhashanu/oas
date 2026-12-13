"""Scoped, HMAC-SHA256 + Bearer-signed HTTP client for ToolBox24 /internal-oas-db/v1/*."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from oas.domain.errors import (
    ConflictError,
    NotFoundError,
    OASError,
    PolicyDeniedError,
    ValidationError,
)
from oas.observability import get_logger

logger = get_logger(__name__)

_XSS_RE = re.compile(r"<\s*(?:script|iframe|object|embed|svg\s+on)|javascript\s*:|\bon[a-z]+\s*=", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"\{\{[^}]+\}\}|\[INSERT[^\]]*\]", re.IGNORECASE)
_STRUCTURAL_BLOCK_RE = re.compile(
    r"(?:<\s*(?:li|code|pre|table|h2|h3|dl)\b|```|\b(?:formula|example|step\s+1|si\s+unit)\b|\s=\s)",
    re.IGNORECASE,
)
_WORD_TOKEN_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)


def _strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "")


def _token_jaccard(a: str, b: str) -> float:
    ta = set(_WORD_TOKEN_RE.findall(_strip_html_tags(a).lower()))
    tb = set(_WORD_TOKEN_RE.findall(_strip_html_tags(b).lower()))
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def build_canonical_hmac_payload(
    *,
    timestamp: str,
    method: str,
    path: str,
    query: str,
    raw_body: bytes,
) -> str:
    """Build exact canonical string matching ToolBox24 InternalOasDb::build_canonical_hmac_payload."""
    norm_path = "/" + path.strip("/")
    sorted_q = ""
    if query:
        pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != "altum"]
        pairs.sort(key=lambda kv: (kv[0], kv[1]))
        sorted_q = urlencode(pairs)
    body_sha = hashlib.sha256(raw_body).hexdigest()
    return f"{timestamp}\n{method.upper()}\n{norm_path}\n{sorted_q}\n{body_sha}"


def sign_bridge_request(
    *,
    secret: str,
    timestamp: str,
    method: str,
    url: str,
    raw_body: bytes,
) -> str:
    """Compute hex HMAC-SHA256 signature for an internal ToolBox24 DB API request."""
    parts = urlsplit(url)
    canonical = build_canonical_hmac_payload(
        timestamp=timestamp,
        method=method,
        path=parts.path or "/",
        query=parts.query or "",
        raw_body=raw_body,
    )
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


class Toolbox24DbApiClient:
    """Typed, HMAC-signed client for live ToolBox24 MariaDB SEO/Indexability operations."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        hmac_secret: str | None = None,
        daily_edit_cap: int = 20,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._token = (token or "").strip() or None
        self._hmac_secret = (hmac_secret or "").strip() or None
        self._daily_edit_cap = max(1, int(daily_edit_cap))
        self._timeout = timeout_seconds
        self._edits_today_utc: dict[str, int] = {}

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url and self._token and self._hmac_secret)

    def _check_and_bump_local_edit_cap(self) -> None:
        day_key = time.strftime("%Y-%m-%d", time.gmtime())
        used = self._edits_today_utc.get(day_key, 0)
        if used >= self._daily_edit_cap:
            raise PolicyDeniedError(
                "ONPAGE_DAILY_EDIT_CAP_REACHED",
                f"Daily on-page SEO edit cap ({self._daily_edit_cap}) reached.",
            )
        self._edits_today_utc[day_key] = used + 1

    def _validate_seo_payload_local(
        self, payload: dict[str, Any], *, baseline_text: str | None = None
    ) -> None:
        for field in (
            "meta_title",
            "title",
            "h1_title",
            "h1",
            "meta_description",
            "content_top",
            "content_bottom",
            "content_html",
        ):
            val = payload.get(field)
            if isinstance(val, str):
                if _XSS_RE.search(val):
                    raise ValidationError(f"Disallowed script/XSS pattern in '{field}'")
                if _PLACEHOLDER_RE.search(val):
                    raise ValidationError(f"Unresolved template placeholder in '{field}'")

        for meta_field in ("meta_title", "title", "meta_description"):
            mval = payload.get(meta_field)
            if isinstance(mval, str) and mval.strip():
                counts: dict[str, int] = {}
                for tok in re.findall(r"[a-z0-9]{4,}", mval.lower()):
                    counts[tok] = counts.get(tok, 0) + 1
                    if counts[tok] > 3:
                        raise ValidationError(
                            f"Keyword stuffing detected in '{meta_field}' ('{tok}' repeated >3 times)"
                        )

        raw_faqs = payload.get("faqs") if "faqs" in payload else payload.get("faq_json")
        has_valid_faqs = False
        if raw_faqs is not None:
            parsed_faqs = json.loads(raw_faqs) if isinstance(raw_faqs, str) else raw_faqs
            if not isinstance(parsed_faqs, list):
                raise ValidationError("faqs/faq_json must be a list of Q&A objects")
            for fq in parsed_faqs:
                if not isinstance(fq, dict) or not (
                    (fq.get("question") and fq.get("answer")) or (fq.get("q") and fq.get("a"))
                ):
                    raise ValidationError("Each FAQ entry must provide question and answer")
            has_valid_faqs = len(parsed_faqs) >= 1

        has_valid_schema = False
        if "schema_json" in payload and payload["schema_json"] is not None:
            raw = payload["schema_json"]
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(parsed, dict) or not parsed.get("@context") or not parsed.get("@type"):
                raise ValidationError("schema_json must be a JSON-LD object with @context and @type")
            has_valid_schema = True

        has_valid_links = False
        if "internal_links_json" in payload and payload["internal_links_json"] is not None:
            links = payload["internal_links_json"]
            if isinstance(links, str):
                links = json.loads(links)
            if not isinstance(links, list):
                raise ValidationError("internal_links_json must be a list of {href, anchor}")
            for item in links:
                if not isinstance(item, dict) or not item.get("href") or not item.get("anchor"):
                    raise ValidationError("Each internal_links_json item requires href and anchor")
                href = str(item["href"]).strip()
                if not (
                    (href.startswith("/") and not href.startswith("//"))
                    or href.startswith("https://www.toolbox24.org/")
                ):
                    raise ValidationError(f"Invalid internal link href '{href}'")
            has_valid_links = len(links) >= 1

        body_parts = [
            str(payload[k]).strip()
            for k in ("content_top", "content_bottom", "content_html")
            if isinstance(payload.get(k), str) and str(payload[k]).strip()
        ]
        if body_parts:
            new_body = "\n".join(body_parts)
            new_struct_count = len(_STRUCTURAL_BLOCK_RE.findall(new_body))
            has_structural_value = (
                new_struct_count > 0 or has_valid_faqs or has_valid_schema or has_valid_links
            )
            if not has_structural_value and len(_strip_html_tags(new_body).strip()) < 120:
                raise ValidationError(
                    "Body SEO/GEO edit lacks concrete structural value-add (FAQ, schema, internal links, example, code, table, or list)."
                )
            if baseline_text and baseline_text.strip():
                base_plain = _strip_html_tags(baseline_text).strip()
                new_plain = _strip_html_tags(new_body).strip()
                len_change_ratio = abs(len(new_plain) - len(base_plain)) / max(1, len(base_plain))
                base_struct_count = len(_STRUCTURAL_BLOCK_RE.findall(baseline_text))
                added_structural_block = (
                    new_struct_count > base_struct_count
                    or has_valid_faqs
                    or has_valid_schema
                    or has_valid_links
                )
                if (
                    len_change_ratio < 0.15
                    and not added_structural_block
                    and _token_jaccard(new_plain, base_plain) >= 0.85
                ):
                    raise ValidationError(
                        "Rejected boilerplate/synonym-swap rewrite lacking new structural value."
                    )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured or self._token is None or self._hmac_secret is None:
            raise ValidationError(
                "OAS_TOOLBOX24_DB_API_URL, TOKEN, and HMAC_SECRET must be configured."
            )

        clean_path = path.lstrip("/")
        base_prefix = (
            self._base_url
            if self._base_url.endswith("/internal-oas-db/v1")
            else f"{self._base_url}/internal-oas-db/v1"
        )
        url = f"{base_prefix}/{clean_path}"
        raw_body = (
            json.dumps(json_body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if json_body is not None
            else b""
        )

        # Build canonical query string matching httpx request
        query_items = sorted(
            ((str(k), str(v)) for k, v in (params or {}).items() if v is not None),
            key=lambda kv: (kv[0], kv[1]),
        )
        full_url = f"{url}?{urlencode(query_items)}" if query_items else url
        ts = str(int(time.time()))
        sig = sign_bridge_request(
            secret=self._hmac_secret,
            timestamp=ts,
            method=method.upper(),
            url=full_url,
            raw_body=raw_body,
        )
        headers = {
            "Authorization": f"Bearer {self._token}",
            "X-OAS-Timestamp": ts,
            "X-OAS-Signature": sig,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            resp = await client.request(method.upper(), full_url, headers=headers, content=raw_body)

        if resp.status_code == 404:
            raise NotFoundError(f"ToolBox24 DB API resource not found: {full_url}")
        if resp.status_code == 409:
            raise ConflictError(resp.text[:300])
        if resp.status_code == 403:
            raise PolicyDeniedError("TB24_DB_BRIDGE_FORBIDDEN", resp.text[:300])
        if resp.status_code >= 400:
            raise OASError(f"ToolBox24 DB API {method} {path} HTTP {resp.status_code}: {resp.text[:400]}")

        data = resp.json() if resp.content else {}
        return data if isinstance(data, dict) else {"data": data}

    async def list_tools(
        self,
        *,
        is_indexable: bool | None = None,
        tool_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": max(1, min(limit, 100)), "offset": max(0, offset)}
        if is_indexable is not None:
            params["is_indexable"] = 1 if is_indexable else 0
        if tool_type:
            params["type"] = tool_type
        return await self._request("GET", "tools", params=params)

    async def get_tool(self, slug: str, *, language: str = "english") -> dict[str, Any]:
        clean = slug.strip().lstrip("/")
        return await self._request("GET", f"tools/{clean}", params={"language": language})

    async def patch_tool_seo(
        self,
        slug: str,
        payload: dict[str, Any],
        *,
        changed_by: str = "oas:sage",
        cycle_id: int | None = None,
        expected_revision_id: int | None = None,
        baseline_text: str | None = None,
    ) -> dict[str, Any]:
        clean = slug.strip().lstrip("/")
        self._validate_seo_payload_local(payload, baseline_text=baseline_text)
        self._check_and_bump_local_edit_cap()
        body = {
            **payload,
            "changed_by": changed_by,
        }
        if cycle_id is not None:
            body["cycle_id"] = cycle_id
        if expected_revision_id is not None:
            body["expected_revision_id"] = expected_revision_id
        return await self._request("PATCH", f"tools/{clean}/seo", json_body=body)

    async def rollback_tool_seo(
        self,
        slug: str,
        *,
        revision_id: int | None = None,
        expected_revision_id: int | None = None,
        reason: str = "closed_loop_regression",
    ) -> dict[str, Any]:
        clean = slug.strip().lstrip("/")
        body: dict[str, Any] = {"reason": reason}
        if revision_id is not None:
            body["revision_id"] = revision_id
        if expected_revision_id is not None:
            body["expected_revision_id"] = expected_revision_id
        return await self._request("POST", f"tools/{clean}/rollback", json_body=body)

    async def rotate_indexability(
        self,
        slug: str,
        *,
        is_indexable: bool,
        swap_out_slug: str | None = None,
    ) -> dict[str, Any]:
        clean = slug.strip().lstrip("/")
        body: dict[str, Any] = {"is_indexable": 1 if is_indexable else 0}
        if swap_out_slug:
            body["swap_out_slug"] = swap_out_slug.strip().lstrip("/")
        return await self._request("PATCH", f"tools/{clean}/indexability", json_body=body)

    async def get_sitemap_parity(self) -> dict[str, Any]:
        return await self._request("GET", "sitemap/parity")

    async def purge_cache(
        self,
        *,
        urls: list[str] | None = None,
        slugs: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if urls:
            body["urls"] = urls[:30]
        if slugs:
            body["slugs"] = slugs[:30]
        return await self._request("POST", "cache/purge", json_body=body)
