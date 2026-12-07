"""Local JSON / built-in catalog adapter with BM25-style weighted token matching."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from oas.infra.site_adapters.base import CatalogMatch

_TOKEN_RE = re.compile(r"[a-z0-9]+")

DEFAULT_CATALOG_ITEMS: list[dict[str, Any]] = [
    {"slug": "torque-converter", "title": "Torque Converter", "tags": ["torque", "nm", "ft-lb", "moment"]},
    {"slug": "pressure-converter", "title": "Pressure Converter", "tags": ["pressure", "psi", "bar", "pascal"]},
    {"slug": "temperature-converter", "title": "Temperature Converter", "tags": ["temperature", "celsius", "fahrenheit", "kelvin"]},
    {"slug": "length-converter", "title": "Length and Distance Converter", "tags": ["length", "distance", "meter", "inch", "mile"]},
    {"slug": "weight-converter", "title": "Mass and Weight Converter", "tags": ["mass", "weight", "kg", "pound", "gram"]},
    {"slug": "volume-converter", "title": "Volume Converter", "tags": ["volume", "liter", "gallon", "cubic"]},
    {"slug": "energy-converter", "title": "Energy Converter", "tags": ["energy", "joule", "btu", "kwh", "calorie"]},
    {"slug": "power-converter", "title": "Power Converter", "tags": ["power", "watt", "horsepower", "kw"]},
    {"slug": "force-converter", "title": "Force Converter", "tags": ["force", "newton", "lbf", "dyne"]},
    {"slug": "angle-converter", "title": "Angle Converter", "tags": ["angle", "radian", "degree"]},
    {"slug": "time-converter", "title": "Time Converter", "tags": ["time", "second", "hour", "duration"]},
    {"slug": "speed-converter", "title": "Speed and Velocity Converter", "tags": ["speed", "velocity", "mph", "kph", "mps"]},
    {"slug": "area-converter", "title": "Area Converter", "tags": ["area", "square", "hectare", "acre"]},
    {"slug": "density-converter", "title": "Density Converter", "tags": ["density", "kg/m3", "specific gravity"]},
    {"slug": "unit-converter", "title": "ISO 80000 Unit Converter", "tags": ["unit", "conversion", "converter", "calculator", "si", "metric"]},
]


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def rank_catalog_items(
    items: list[dict[str, Any]],
    *,
    base_url: str,
    anchor_text: str | None,
    page_section: str | None,
    broken_url: str | None,
    limit: int = 3,
) -> list[CatalogMatch]:
    """Compute weighted BM25-inspired overlap scores normalized to [0.0, 1.0]."""
    query_parts = [anchor_text or "", page_section or "", broken_url or ""]
    query_tokens = _tokenize(" ".join(query_parts))
    if not query_tokens or not items:
        return []

    doc_tokens_list: list[list[str]] = []
    df: Counter[str] = Counter()
    for item in items:
        slug = str(item.get("slug") or "")
        title = str(item.get("title") or "")
        tags = " ".join(str(t) for t in item.get("tags", []))
        tokens = _tokenize(f"{slug.replace('-', ' ')} {title} {tags}")
        doc_tokens_list.append(tokens)
        df.update(set(tokens))

    n_docs = len(items)
    avgdl = sum(len(t) for t in doc_tokens_list) / max(n_docs, 1)
    k1, b = 1.2, 0.75

    q_set = list(dict.fromkeys(query_tokens))
    max_idf = sum(math.log(1.0 + (n_docs - df[q] + 0.5) / (df[q] + 0.5)) for q in q_set)
    if max_idf <= 0.0:
        max_idf = 1.0

    scored: list[CatalogMatch] = []
    clean_base = base_url.rstrip("/")
    for item, doc_tokens in zip(items, doc_tokens_list, strict=True):
        if not doc_tokens:
            continue
        tf = Counter(doc_tokens)
        dl = len(doc_tokens)
        raw_score = 0.0
        for q in q_set:
            if q not in tf:
                continue
            idf = math.log(1.0 + (n_docs - df[q] + 0.5) / (df[q] + 0.5))
            freq = tf[q]
            denom = freq + k1 * (1 - b + b * (dl / max(avgdl, 1.0)))
            raw_score += idf * (freq * (k1 + 1)) / denom
        norm_score = min(1.0, raw_score / max_idf)
        if norm_score > 0.0:
            slug = str(item["slug"]).lstrip("/")
            scored.append(
                CatalogMatch(
                    slug=slug,
                    url=f"{clean_base}/{slug}",
                    title=str(item.get("title") or slug),
                    score=round(norm_score, 4),
                )
            )

    scored.sort(key=lambda m: m.score, reverse=True)
    return scored[:limit]


class StaticJsonCatalogAdapter:
    """In-memory / local JSON site catalog fallback for dev, staging, and tests."""

    def __init__(self, *, base_url: str, json_path: Path | None = None) -> None:
        self._base_url = base_url
        if json_path and json_path.exists():
            data = json.loads(json_path.read_text(encoding="utf-8"))
            self._items: list[dict[str, Any]] = list(data)
        else:
            self._items = list(DEFAULT_CATALOG_ITEMS)

    async def search(
        self,
        *,
        anchor_text: str | None,
        page_section: str | None,
        broken_url: str | None,
        limit: int = 3,
    ) -> list[CatalogMatch]:
        return rank_catalog_items(
            self._items,
            base_url=self._base_url,
            anchor_text=anchor_text,
            page_section=page_section,
            broken_url=broken_url,
            limit=limit,
        )

    async def get_crawl_budget_stats(self) -> dict[str, Any]:
        return {
            "source": "static_catalog",
            "total_routes": len(self._items),
            "indexable_routes": len(self._items),
        }

    async def ping(self) -> dict[str, Any]:
        return {"status": "static_fallback", "items": len(self._items)}
