"""Local JSON / built-in catalog adapter with pre-indexed BM25-style weighted token matching."""

from __future__ import annotations

import json
import math
import re
from bisect import bisect_left
from collections import Counter, defaultdict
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
    {"slug": "avif-to-png", "title": "AVIF to PNG Converter", "tags": ["avif", "png", "image", "converter"]},
]


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _item_tokens(item: dict[str, Any]) -> list[str]:
    slug = str(item.get("slug") or "")
    title = str(item.get("title") or "")
    tags = " ".join(str(t) for t in item.get("tags", ()))
    category = str(item.get("category") or "")
    return _tokenize(f"{slug.replace('-', ' ')} {title} {tags} {category.replace('-', ' ')}")


def _canonical_url(clean_base: str, raw_slug: str) -> str:
    slug = raw_slug.strip("/")
    return f"{clean_base}/" if not slug else f"{clean_base}/{slug}"


def _load_catalog_payload(json_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        metadata = {k: v for k, v in raw.items() if k != "items"}
        return [dict(item) for item in raw["items"] if isinstance(item, dict)], metadata
    if isinstance(raw, list):
        return [dict(item) for item in raw if isinstance(item, dict)], {}
    raise ValueError(f"Unsupported catalog JSON format in '{json_path}'")


class _CatalogBM25Index:
    """In-memory inverted BM25 index supporting fast queries across 100k+ routes."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items
        self._n_docs = len(items)
        self._doc_lengths: list[int] = [0] * self._n_docs
        self._df: Counter[str] = Counter()
        self._post_ids: dict[str, list[int]] = defaultdict(list)
        self._post_tfs: dict[str, list[int]] = defaultdict(list)

        total_tokens = 0
        for idx, item in enumerate(items):
            tokens = _item_tokens(item)
            dl = len(tokens)
            self._doc_lengths[idx] = dl
            total_tokens += dl
            if not tokens:
                continue
            tf = Counter(tokens)
            for tok, freq in tf.items():
                self._post_ids[tok].append(idx)
                self._post_tfs[tok].append(freq)
                self._df[tok] += 1

        self._avgdl = total_tokens / max(self._n_docs, 1)

    def _accumulate_term(
        self,
        raw_scores: dict[int, float],
        *,
        tok: str,
        idf: float,
        avgdl: float,
        candidate_docs: set[int] | None = None,
    ) -> None:
        doc_ids = self._post_ids.get(tok)
        if not doc_ids:
            return
        doc_tfs = self._post_tfs[tok]
        k1, b = 1.2, 0.75

        if candidate_docs is not None and len(doc_ids) > 4 * max(len(candidate_docs), 1):
            n_post = len(doc_ids)
            for doc_idx in candidate_docs:
                pos = bisect_left(doc_ids, doc_idx)
                if pos < n_post and doc_ids[pos] == doc_idx:
                    freq = doc_tfs[pos]
                    dl = self._doc_lengths[doc_idx]
                    denom = freq + k1 * (1.0 - b + b * (dl / avgdl))
                    raw_scores[doc_idx] += idf * (freq * (k1 + 1.0)) / denom
            return

        for doc_idx, freq in zip(doc_ids, doc_tfs, strict=True):
            if candidate_docs is not None and doc_idx not in candidate_docs:
                continue
            dl = self._doc_lengths[doc_idx]
            denom = freq + k1 * (1.0 - b + b * (dl / avgdl))
            raw_scores[doc_idx] += idf * (freq * (k1 + 1.0)) / denom

    def search(
        self,
        *,
        base_url: str,
        anchor_text: str | None,
        page_section: str | None,
        broken_url: str | None,
        page_title: str | None = None,
        context_text: str | None = None,
        limit: int = 3,
    ) -> list[CatalogMatch]:
        """Rank indexed items using weighted BM25 overlap normalized to `[0.0, 1.0]`."""
        query_parts = [
            anchor_text or "",
            page_section or "",
            broken_url or "",
            page_title or "",
            context_text or "",
        ]
        query_tokens = _tokenize(" ".join(query_parts))
        if not query_tokens or self._n_docs == 0 or limit <= 0:
            return []

        q_set = list(dict.fromkeys(query_tokens))
        idf_by_q: dict[str, float] = {}
        max_idf = 0.0
        for q in q_set:
            df_q = self._df[q]
            idf = math.log(1.0 + (self._n_docs - df_q + 0.5) / (df_q + 0.5))
            idf_by_q[q] = idf
            max_idf += idf
        if max_idf <= 0.0:
            max_idf = 1.0

        # On large catalogs (>200 docs), restrict candidate expansion to non-ubiquitous terms
        candidate_docs: set[int] | None = None
        if self._n_docs > 200 and len(q_set) > 1:
            rare = [q for q in q_set if 0 < self._df[q] <= int(0.25 * self._n_docs)]
            if rare:
                candidate_docs = set()
                for q in rare:
                    candidate_docs.update(self._post_ids.get(q, ()))

        raw_scores: dict[int, float] = defaultdict(float)
        avgdl = max(self._avgdl, 1.0)
        for q in q_set:
            if candidate_docs is not None and self._df[q] > int(0.5 * self._n_docs):
                continue
            self._accumulate_term(
                raw_scores,
                tok=q,
                idf=idf_by_q[q],
                avgdl=avgdl,
                candidate_docs=candidate_docs,
            )

        clean_base = base_url.rstrip("/")
        norm_query_phrase = " ".join(query_tokens)
        ranked: list[tuple[float, int, int, str, CatalogMatch]] = []
        for doc_idx, raw_score in raw_scores.items():
            if raw_score <= 0.0:
                continue
            item = self._items[doc_idx]
            if "slug" not in item or item["slug"] is None:
                continue
            raw_slug = str(item["slug"])
            clean_slug = raw_slug.strip("/")
            unclipped_norm = raw_score / max_idf
            # Prefer exact phrase order (e.g. "newton meter to foot pound" over reverse pair)
            slug_phrase = clean_slug.replace("-", " ")
            if len(slug_phrase) >= 3 and slug_phrase in norm_query_phrase:
                unclipped_norm += 0.05
            # Prefer indexable top-500 canonical routes on close ties; down-weight non-indexable duplicates
            is_indexable = bool(item.get("is_indexable", True))
            unclipped_norm *= 1.15 if is_indexable else 0.82
            norm_score = round(min(1.0, unclipped_norm), 4)
            if norm_score <= 0.0:
                continue
            is_idx_rank = 0 if is_indexable else 1
            match = CatalogMatch(
                slug=clean_slug,
                url=_canonical_url(clean_base, raw_slug),
                title=str(item.get("title") or clean_slug or "Home"),
                score=norm_score,
            )
            ranked.append((-unclipped_norm, is_idx_rank, len(clean_slug), clean_slug, match))

        ranked.sort(key=lambda entry: (entry[0], entry[1], entry[2], entry[3]))
        return [entry[4] for entry in ranked[:limit]]


def rank_catalog_items(
    items: list[dict[str, Any]],
    *,
    base_url: str,
    anchor_text: str | None,
    page_section: str | None,
    broken_url: str | None,
    page_title: str | None = None,
    context_text: str | None = None,
    limit: int = 3,
) -> list[CatalogMatch]:
    """Compute weighted BM25-inspired overlap scores normalized to `[0.0, 1.0]`."""
    if not items:
        return []
    return _CatalogBM25Index(items).search(
        base_url=base_url,
        anchor_text=anchor_text,
        page_section=page_section,
        broken_url=broken_url,
        page_title=page_title,
        context_text=context_text,
        limit=limit,
    )


class StaticJsonCatalogAdapter:
    """In-memory / local JSON site catalog supporting 100k+ live routes and SEO boundaries."""

    def __init__(self, *, base_url: str, json_path: Path | None = None) -> None:
        self._base_url = base_url
        self._json_path = json_path
        self._items: list[dict[str, Any]] = []
        self._metadata: dict[str, Any] = {}
        self._loaded_from_file = False
        self._route_type_counts: list[dict[str, Any]] = []
        self._category_counts: list[dict[str, Any]] = []
        self._index = _CatalogBM25Index([])
        self.reload()

    def reload(self, json_path: Path | None = None) -> int:
        """Load or reload catalog items from `json_path` (or built-in fallback) and rebuild index."""
        if json_path is not None:
            self._json_path = json_path
        if self._json_path and self._json_path.exists():
            items, metadata = _load_catalog_payload(self._json_path)
            self._items = items
            self._metadata = metadata
            self._loaded_from_file = True
        else:
            self._items = [dict(item) for item in DEFAULT_CATALOG_ITEMS]
            self._metadata = {}
            self._loaded_from_file = False
        rt_counts: Counter[str] = Counter()
        cat_counts: Counter[str] = Counter()
        for item in self._items:
            rt = str(item.get("route_type") or "").strip()
            if rt:
                rt_counts[rt] += 1
            cat = str(item.get("category") or "").strip()
            if cat:
                cat_counts[cat] += 1
        self._route_type_counts = [
            {"value": k, "count": v} for k, v in rt_counts.most_common()
        ]
        self._category_counts = [
            {"value": k, "count": v} for k, v in cat_counts.most_common(120)
        ]
        self._index = _CatalogBM25Index(self._items)
        return len(self._items)

    async def get_catalog_summary(self) -> dict[str, Any]:
        """Return stats, health ping, scrape metadata, and facet distributions."""
        stats = await self.get_crawl_budget_stats()
        ping = await self.ping()
        return {
            "site_base_url": self._base_url.rstrip("/"),
            "catalog_path": str(self._json_path) if self._json_path else None,
            "stats": stats,
            "ping": ping,
            "scrape_stats": self._metadata.get("stats") or {},
            "facets": {
                "route_types": self._route_type_counts,
                "categories": self._category_counts,
            },
        }

    async def list_routes(
        self,
        *,
        q: str | None = None,
        route_type: str | None = None,
        category: str | None = None,
        is_indexable: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Filter and paginate routes from the in-memory catalog."""
        q_low = q.strip().lower() if q else ""
        rt_filter = route_type.strip().lower() if route_type else ""
        cat_filter = category.strip().lower() if category else ""
        clean_base = self._base_url.rstrip("/")

        matched: list[dict[str, Any]] = []
        for item in self._items:
            if "slug" not in item or item["slug"] is None:
                continue
            item_indexable = bool(item.get("is_indexable", True))
            if is_indexable is not None and item_indexable != is_indexable:
                continue
            item_rt = str(item.get("route_type") or "")
            if rt_filter and item_rt.lower() != rt_filter:
                continue
            item_cat = str(item.get("category") or "")
            if cat_filter and item_cat.lower() != cat_filter:
                continue
            if q_low:
                slug_s = str(item.get("slug") or "").lower()
                title_s = str(item.get("title") or "").lower()
                cat_s = item_cat.lower()
                tags_list = item.get("tags") or ()
                matched_text = (
                    q_low in slug_s
                    or q_low in title_s
                    or q_low in cat_s
                    or any(q_low in str(t).lower() for t in tags_list)
                )
                if not matched_text:
                    continue
            matched.append(item)

        total = len(matched)
        page = matched[offset : offset + limit]
        rows = [
            {
                "slug": str(it["slug"]).strip("/"),
                "url": _canonical_url(clean_base, str(it["slug"])),
                "title": str(it.get("title") or str(it["slug"]).strip("/") or "Home"),
                "route_type": str(it.get("route_type") or "tool"),
                "category": it.get("category"),
                "is_indexable": bool(it.get("is_indexable", True)),
                "tags": list(it.get("tags") or ()),
            }
            for it in page
        ]
        return {
            "items": rows,
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def search(
        self,
        *,
        anchor_text: str | None,
        page_section: str | None,
        broken_url: str | None,
        page_title: str | None = None,
        context_text: str | None = None,
        limit: int = 3,
    ) -> list[CatalogMatch]:
        return self._index.search(
            base_url=self._base_url,
            anchor_text=anchor_text,
            page_section=page_section,
            broken_url=broken_url,
            page_title=page_title,
            context_text=context_text,
            limit=limit,
        )

    async def get_crawl_budget_stats(self) -> dict[str, Any]:
        total = len(self._items)
        indexable = sum(1 for item in self._items if item.get("is_indexable", True))
        pct = round((indexable / total) * 100, 2) if total else 0.0
        stats: dict[str, Any] = {
            "source": "live_json_catalog" if self._loaded_from_file else "static_catalog",
            "total_routes": total,
            "indexable_routes": indexable,
            "indexable_pct": pct,
        }
        scraped_at = self._metadata.get("scraped_at")
        if scraped_at:
            stats["scraped_at"] = scraped_at
        return stats

    async def list_indexable_urls(self) -> set[str]:
        """Return canonical indexable tool URLs known to the catalog."""
        clean_base = self._base_url.rstrip("/")
        return {
            _canonical_url(clean_base, str(item["slug"]))
            for item in self._items
            if "slug" in item and item["slug"] is not None and item.get("is_indexable", True)
        }

    def has_slug(self, slug: str) -> dict[str, Any] | bool:
        """Synchronously check whether a tool slug exists in the loaded catalog."""
        clean = slug.strip("/").lower()
        if not clean:
            return False
        for item in self._items:
            if str(item.get("slug") or "").strip("/").lower() == clean:
                return item
        return False

    async def ping(self) -> dict[str, Any]:
        total = len(self._items)
        indexable = sum(1 for item in self._items if item.get("is_indexable", True))
        payload: dict[str, Any] = {
            "status": "json_catalog" if self._loaded_from_file else "static_fallback",
            "items": total,
            "indexable_routes": indexable,
        }
        if self._metadata.get("scraped_at"):
            payload["scraped_at"] = self._metadata["scraped_at"]
        return payload
