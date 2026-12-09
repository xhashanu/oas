"""SSRF-safe live catalog scraper for toolbox24.org routes and SEO boundaries."""

from __future__ import annotations

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from oas.infra.http_safe import SafeHttpClient

_TB24_ASSIGN_RE = re.compile(r"window\.__TB24_CAT__\[[^\]]+\]\s*=\s*\{")
_SCRAPER_MAX_BODY_BYTES = 16 * 1024 * 1024
_DEFAULT_CONCURRENCY = 8


def _normalize_base_url(base_url: str) -> str:
    return base_url.rstrip("/")


def _url_to_slug(raw_url: str, *, base_url: str) -> str:
    """Convert an absolute or relative target URL into a canonical route slug."""
    clean_base = _normalize_base_url(base_url)
    candidate = raw_url.strip()
    if candidate.startswith(("http://", "https://")):
        parsed = urlparse(candidate)
        base_parsed = urlparse(clean_base)
        if parsed.netloc.lower() == base_parsed.netloc.lower():
            path = parsed.path
        else:
            path = candidate
    else:
        path = candidate
    slug = path.strip("/")
    return slug


def _extract_xml_locs(xml_text: str) -> list[str]:
    """Extract `<loc>` URLs from an XML sitemap or sitemapindex document."""
    root = ET.fromstring(xml_text)
    locs: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("loc") and elem.text:
            url = elem.text.strip()
            if url:
                locs.append(url)
    return locs


def parse_converter_bundle_js(js_text: str) -> dict[str, Any]:
    """Decode the `window.__TB24_CAT__[...]` JSON object from a converter bundle JS file."""
    match = _TB24_ASSIGN_RE.search(js_text)
    if match is None:
        raise ValueError("Missing window.__TB24_CAT__ JSON assignment in converter bundle")
    payload, _ = json.JSONDecoder().raw_decode(js_text, match.end() - 1)
    if not isinstance(payload, dict):
        raise ValueError("Expected JSON object in converter bundle assignment")
    return payload


_COMMON_UNIT_ALIASES: dict[str, tuple[str, ...]] = {
    "lb": ("lbs",),
    "pound": ("lbs", "lb"),
    "kilogram": ("kg", "kgs"),
    "gram": ("g", "gm"),
    "milligram": ("mg",),
    "ounce": ("oz",),
    "meter": ("m", "meters"),
    "kilometer": ("km", "kms", "kilometers"),
    "centimeter": ("cm", "centimeters"),
    "millimeter": ("mm", "millimeters"),
    "inch": ("in", "inches"),
    "foot": ("ft", "feet"),
    "yard": ("yd", "yards"),
    "mile": ("mi", "miles"),
    "kilometer-per-hour": ("kph", "kmh"),
    "mile-per-hour": ("mph",),
    "meter-per-second": ("mps",),
    "degree-celsius": ("c", "celsius"),
    "degree-fahrenheit": ("f", "fahrenheit"),
    "kelvin": ("k",),
    "liter": ("l", "liters", "litre", "litres"),
    "milliliter": ("ml",),
    "gallon-us": ("gallon", "gal", "gallons"),
    "second": ("s", "sec", "secs", "seconds"),
    "minute": ("min", "mins", "minutes"),
    "hour": ("h", "hr", "hrs", "hours"),
}


def _unit_display_info(units_data: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Build lookup from unit keys/aliases/symbols to `(display_name, symbol)`."""
    lookup: dict[str, tuple[str, str]] = {}
    for raw_key, meta in units_data.items():
        if not isinstance(meta, dict):
            continue
        name = str(meta.get("name") or raw_key.replace("_", " ").title()).strip()
        symbol = str(meta.get("symbol") or "").strip()
        entry = (name, symbol)
        norm_key = str(raw_key).strip().lower()
        hyphen_key = norm_key.replace("_", "-")
        lookup[norm_key] = entry
        lookup[hyphen_key] = entry
        for alias in _COMMON_UNIT_ALIASES.get(hyphen_key, ()):
            lookup.setdefault(alias, entry)
        if symbol:
            sym_slug = re.sub(r"[^a-z0-9]+", "-", symbol.lower()).strip("-")
            if sym_slug:
                lookup.setdefault(sym_slug, entry)
                for alias in _COMMON_UNIT_ALIASES.get(sym_slug, ()):
                    lookup.setdefault(alias, entry)
                if not sym_slug.endswith("s"):
                    lookup.setdefault(f"{sym_slug}s", entry)
    return lookup


def _humanize_slug_part(slug_part: str) -> str:
    return slug_part.replace("-", " ").replace("_", " ").strip().title()


def _format_pair_metadata(
    from_key: str,
    to_key: str,
    *,
    category_slug: str,
    category_name: str,
    discipline: str,
    unit_lookup: dict[str, tuple[str, str]],
) -> tuple[str, str, list[str]]:
    """Return `(slug, title, tags)` for a unit or currency converter pair."""
    from_slug = from_key.strip().lower().replace("_", "-").strip("/")
    to_slug = to_key.strip().lower().replace("_", "-").strip("/")
    pair_slug = f"{from_slug}-to-{to_slug}"

    from_info = unit_lookup.get(from_slug) or unit_lookup.get(from_key.strip().lower())
    to_info = unit_lookup.get(to_slug) or unit_lookup.get(to_key.strip().lower())

    from_name = from_info[0] if from_info else _humanize_slug_part(from_slug)
    to_name = to_info[0] if to_info else _humanize_slug_part(to_slug)
    title = f"{from_name} to {to_name} Converter"

    tags_list: list[str] = [category_slug]
    if category_name and category_name.lower() != category_slug:
        tags_list.append(category_name.lower())
    if discipline:
        tags_list.append(discipline.replace("-", " "))
    for info in (from_info, to_info):
        if info:
            if info[0]:
                tags_list.append(info[0].lower())
            if info[1]:
                tags_list.append(info[1].lower())

    dedup_tags = list(dict.fromkeys(t for t in tags_list if t))
    return pair_slug, title, dedup_tags


def _iter_converter_pairs(
    bundle: dict[str, Any] | None,
    *,
    fallback_units: dict[str, Any] | None,
) -> list[tuple[str, str]]:
    """Extract ordered `(from_unit, to_unit)` pairs from JS bundle or fallback units."""
    active_pairs = bundle.get("activePairs") if isinstance(bundle, dict) else None
    all_active = bool(bundle.get("allPairsActive")) if isinstance(bundle, dict) else False

    if isinstance(active_pairs, dict) and active_pairs:
        pairs: list[tuple[str, str]] = []
        for from_key, targets in active_pairs.items():
            if isinstance(targets, dict):
                for to_key, enabled in targets.items():
                    if enabled and str(from_key) != str(to_key):
                        pairs.append((str(from_key), str(to_key)))
            elif isinstance(targets, list):
                for to_key in targets:
                    if str(from_key) != str(to_key):
                        pairs.append((str(from_key), str(to_key)))
        if pairs:
            return pairs

    units_source = (
        bundle.get("unitsData")
        if isinstance(bundle, dict) and isinstance(bundle.get("unitsData"), dict)
        else fallback_units
    )
    if (all_active or bundle is None) and isinstance(units_source, dict):
        unit_keys = [str(k) for k in units_source.keys()]
        return [(a, b) for a in unit_keys for b in unit_keys if a != b]

    return []


async def fetch_sitemap_indexable_urls(
    http: SafeHttpClient,
    *,
    base_url: str,
    max_concurrency: int = _DEFAULT_CONCURRENCY,
) -> tuple[set[str], dict[str, int]]:
    """Fetch `sitemap.xml` and child sitemaps; return `(indexable_urls, per_sitemap_counts)`."""
    clean_base = _normalize_base_url(base_url)
    root_resp = await http.get(f"{clean_base}/sitemap.xml")
    if root_resp.status_code != 200:
        raise RuntimeError(
            f"Failed to fetch {clean_base}/sitemap.xml: HTTP {root_resp.status_code}"
        )

    child_urls = _extract_xml_locs(root_resp.text)
    if not child_urls:
        return set(), {}

    # Detect whether root document is already a urlset vs a sitemapindex
    root_tag = ET.fromstring(root_resp.text).tag
    if root_tag.endswith("urlset"):
        return set(child_urls), {"sitemap.xml": len(child_urls)}

    sem = asyncio.Semaphore(max_concurrency)

    async def _fetch_child(sm_url: str) -> tuple[str, list[str]]:
        async with sem:
            resp = await http.get(sm_url)
            if resp.status_code != 200:
                raise RuntimeError(f"Failed to fetch child sitemap {sm_url}: HTTP {resp.status_code}")
            locs = _extract_xml_locs(resp.text)
            name = urlparse(sm_url).path.lstrip("/") or sm_url
            return name, locs

    results = await asyncio.gather(*(_fetch_child(u) for u in child_urls))
    indexable: set[str] = set()
    sitemap_counts: dict[str, int] = {}
    for sm_name, locs in results:
        sitemap_counts[sm_name] = len(locs)
        indexable.update(locs)
    return indexable, sitemap_counts


def _upsert_item(
    routes: dict[str, dict[str, Any]],
    *,
    slug: str,
    title: str,
    route_type: str,
    is_indexable: bool,
    category: str | None = None,
    tags: list[str] | None = None,
) -> None:
    existing = routes.get(slug)
    if existing is None:
        item: dict[str, Any] = {
            "slug": slug,
            "title": title,
            "route_type": route_type,
            "is_indexable": is_indexable,
        }
        if category:
            item["category"] = category
        if tags:
            item["tags"] = tags
        routes[slug] = item
        return

    if is_indexable:
        existing["is_indexable"] = True
    if not existing.get("title") and title:
        existing["title"] = title
    if not existing.get("category") and category:
        existing["category"] = category
    if tags:
        merged_tags = list(dict.fromkeys([*existing.get("tags", []), *tags]))
        existing["tags"] = merged_tags


async def scrape_live_catalog(
    base_url: str = "https://toolbox24.org",
    *,
    include_currency_pairs: bool = True,
    max_concurrency: int = _DEFAULT_CONCURRENCY,
    http_client: httpx.AsyncClient | None = None,
    resolve_host_override: bool = False,
) -> dict[str, Any]:
    """Scrape live sitemaps, `ai-catalog.json`, and converter JS bundles into catalog JSON."""
    clean_base = _normalize_base_url(base_url)
    client = http_client or httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=10.0),
        follow_redirects=False,
    )
    close_client = http_client is None

    try:
        safe_http = SafeHttpClient(
            user_agent="OAS-CatalogSync/2.0 (+https://toolbox24.org)",
            connect_timeout=10.0,
            read_timeout=30.0,
            max_bytes=_SCRAPER_MAX_BODY_BYTES,
            http_client=client,
            resolve_host_override=resolve_host_override,
        )

        sitemap_task = fetch_sitemap_indexable_urls(
            safe_http, base_url=clean_base, max_concurrency=max_concurrency
        )
        ai_catalog_task = safe_http.get(f"{clean_base}/ai-catalog.json")
        (indexable_urls, sitemap_counts), ai_resp = await asyncio.gather(
            sitemap_task, ai_catalog_task
        )

        if ai_resp.status_code != 200:
            raise RuntimeError(
                f"Failed to fetch {clean_base}/ai-catalog.json: HTTP {ai_resp.status_code}"
            )
        ai_catalog = json.loads(ai_resp.text)

        indexable_slugs = {
            _url_to_slug(url, base_url=clean_base) for url in indexable_urls
        }

        routes: dict[str, dict[str, Any]] = {}

        # 1. Disciplines (e.g. /discipline/mechanics-metrology)
        disciplines = ai_catalog.get("scientific_disciplines") or {}
        if isinstance(disciplines, dict):
            for disc in disciplines.values():
                if not isinstance(disc, dict):
                    continue
                hub_url = str(disc.get("hub_url") or "")
                disc_slug = _url_to_slug(
                    hub_url or f"discipline/{disc.get('slug', '')}",
                    base_url=clean_base,
                )
                if not disc_slug:
                    continue
                disc_name = str(disc.get("name") or _humanize_slug_part(disc_slug))
                tags = [t for t in [str(disc.get("iso_standard") or ""), str(disc.get("faculty") or "")] if t]
                _upsert_item(
                    routes,
                    slug=disc_slug,
                    title=disc_name,
                    route_type="discipline",
                    is_indexable=disc_slug in indexable_slugs,
                    tags=tags or None,
                )

        # 2. Standalone tool suites + standalone tools
        standalone_count = 0
        suites = ai_catalog.get("standalone_suites") or {}
        if isinstance(suites, dict):
            for suite_key, suite in suites.items():
                if not isinstance(suite, dict):
                    continue
                suite_slug = _url_to_slug(
                    str(suite.get("hub_url") or suite.get("slug") or suite_key),
                    base_url=clean_base,
                )
                suite_name = str(suite.get("name") or _humanize_slug_part(suite_slug))
                if suite_slug:
                    _upsert_item(
                        routes,
                        slug=suite_slug,
                        title=suite_name,
                        route_type="category",
                        category=suite_slug,
                        is_indexable=suite_slug in indexable_slugs,
                        tags=["standalone suite", suite_name.lower()],
                    )
                for tool in suite.get("tools") or []:
                    if not isinstance(tool, dict):
                        continue
                    tool_slug = _url_to_slug(
                        str(tool.get("url") or tool.get("slug") or ""),
                        base_url=clean_base,
                    )
                    if not tool_slug:
                        continue
                    standalone_count += 1
                    _upsert_item(
                        routes,
                        slug=tool_slug,
                        title=str(tool.get("name") or _humanize_slug_part(tool_slug)),
                        route_type="standalone_tool",
                        category=suite_slug or str(suite_key),
                        is_indexable=tool_slug in indexable_slugs,
                        tags=[suite_slug, suite_name.lower(), "tool"],
                    )

        # 3. Converter categories & concurrent JS bundle fetches
        categories = ai_catalog.get("categories") or {}
        cat_items: list[tuple[str, dict[str, Any]]] = (
            list(categories.items())
            if isinstance(categories, dict)
            else [(str(c.get("slug")), c) for c in categories if isinstance(c, dict)]
        )

        sem = asyncio.Semaphore(max_concurrency)

        async def _fetch_bundle(cat_slug: str) -> tuple[str, dict[str, Any] | None]:
            bundle_url = f"{clean_base}/uploads/cache/converters/{cat_slug}.js"
            async with sem:
                resp = await safe_http.get(bundle_url)
                if resp.status_code != 200:
                    return cat_slug, None
                return cat_slug, parse_converter_bundle_js(resp.text)

        bundles_raw = await asyncio.gather(*(_fetch_bundle(slug) for slug, _ in cat_items))
        bundles_by_slug = dict(bundles_raw)

        physical_pairs = 0
        currency_pairs = 0
        missing_bundles: list[str] = []

        for raw_cat_slug, cat_meta in cat_items:
            cat_slug = _url_to_slug(
                str(cat_meta.get("hub_url") or cat_meta.get("slug") or raw_cat_slug),
                base_url=clean_base,
            )
            cat_name = str(cat_meta.get("name") or _humanize_slug_part(cat_slug))
            discipline = str(cat_meta.get("discipline") or "")
            si_unit = str(cat_meta.get("si_unit") or "")

            _upsert_item(
                routes,
                slug=cat_slug,
                title=f"{cat_name} Converter",
                route_type="category",
                category=cat_slug,
                is_indexable=cat_slug in indexable_slugs,
                tags=[
                    t
                    for t in [
                        discipline.replace("-", " "),
                        si_unit.lower(),
                        str(cat_meta.get("si_symbol") or "").lower(),
                        "converter",
                    ]
                    if t
                ],
            )

            bundle = bundles_by_slug.get(raw_cat_slug)
            if bundle is None:
                missing_bundles.append(raw_cat_slug)
                if raw_cat_slug == "currency" and not include_currency_pairs:
                    continue

            fallback_units = cat_meta.get("units") if isinstance(cat_meta.get("units"), dict) else None
            raw_units = bundle.get("unitsData") if isinstance(bundle, dict) else None
            units_data: dict[str, Any] = (
                raw_units if isinstance(raw_units, dict) else (fallback_units or {})
            )
            unit_lookup = _unit_display_info(units_data)
            clean_cat_name = str(
                (bundle or {}).get("cleanCatName") or cat_name
            ).strip()

            pairs = _iter_converter_pairs(bundle, fallback_units=fallback_units)
            for from_key, to_key in pairs:
                pair_slug, pair_title, pair_tags = _format_pair_metadata(
                    from_key,
                    to_key,
                    category_slug=cat_slug,
                    category_name=clean_cat_name,
                    discipline=discipline,
                    unit_lookup=unit_lookup,
                )
                if raw_cat_slug == "currency":
                    currency_pairs += 1
                else:
                    physical_pairs += 1
                _upsert_item(
                    routes,
                    slug=pair_slug,
                    title=pair_title,
                    route_type="converter_pair",
                    category=cat_slug,
                    is_indexable=pair_slug in indexable_slugs,
                    tags=pair_tags,
                )

        # 4. Ensure every sitemap URL (main pages, top500 canonical aliases, extra hubs) is present & indexable
        for idx_slug in sorted(indexable_slugs):
            if idx_slug not in routes:
                if idx_slug == "":
                    title = f"{ai_catalog.get('name') or 'ToolBox24'} Home"
                    r_type = "main"
                elif "-to-" in idx_slug:
                    from_s, to_s = idx_slug.split("-to-", 1)
                    title = f"{_humanize_slug_part(from_s)} to {_humanize_slug_part(to_s)} Converter"
                    r_type = "converter_pair"
                else:
                    title = _humanize_slug_part(idx_slug)
                    r_type = "main"
                _upsert_item(
                    routes,
                    slug=idx_slug,
                    title=title,
                    route_type=r_type,
                    is_indexable=True,
                )
            else:
                routes[idx_slug]["is_indexable"] = True

        items_list = sorted(
            routes.values(),
            key=lambda it: (0 if it.get("is_indexable") else 1, str(it.get("slug") or "")),
        )
        total_routes = len(items_list)
        indexable_routes = sum(1 for it in items_list if it.get("is_indexable"))
        indexable_pct = round((indexable_routes / total_routes) * 100, 2) if total_routes else 0.0

        return {
            "schema_version": 1,
            "site_base_url": clean_base,
            "scraped_at": datetime.now(UTC).isoformat(),
            "stats": {
                "total_routes": total_routes,
                "indexable_routes": indexable_routes,
                "indexable_pct": indexable_pct,
                "physical_converter_pairs": physical_pairs,
                "currency_pairs": currency_pairs,
                "standalone_tools": standalone_count,
                "categories": len(cat_items),
                "disciplines": len(disciplines) if isinstance(disciplines, dict) else 0,
                "missing_bundles": missing_bundles,
                "sitemaps": sitemap_counts,
            },
            "items": items_list,
        }
    finally:
        if close_client:
            await client.aclose()


def write_catalog_json(payload: dict[str, Any], output_path: Path) -> Path:
    """Atomically write compact scraped catalog JSON to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f"{output_path.name}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp_path.replace(output_path)
    return output_path
