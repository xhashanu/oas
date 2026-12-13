"""SQLite-native hybrid RAG long-term qualitative memory service (FTS5 + cosine RRF)."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Any

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.urls import canonical_domain
from oas.infra.embedding_client import (
    EmbeddingClient,
    cosine_similarity,
    pack_vector,
    unpack_vector,
)
from oas.observability import get_logger

logger = get_logger(__name__)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(sk-[A-Za-z0-9_-]{16,})"),
    re.compile(r"(AIza[0-9A-Za-z_-]{20,})"),
    re.compile(r"(ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"(?i)(password|passwd|otp|secret|api_key|token)\s*[:=]\s*\S+"),
)

_ROLE_ALLOWED_MEMORY_TYPES: dict[str, list[str]] = {
    "atlas": ["meeting_decision", "playbook", "seo_lesson", "geo_pattern", "winning_copy", "domain_gotcha", "episodic"],
    "scout": ["domain_gotcha", "playbook", "episodic"],
    "quill": ["winning_copy", "reply_objection", "domain_gotcha", "playbook"],
    "navigator": ["domain_gotcha", "playbook"],
    "sentinel": ["domain_gotcha", "playbook", "seo_lesson", "episodic"],
    "sage": ["seo_lesson", "geo_pattern", "meeting_decision", "playbook"],
    "nova": ["geo_pattern", "seo_lesson", "meeting_decision", "playbook"],
    "forge": ["domain_gotcha", "playbook", "seo_lesson", "episodic"],
    "pulse": ["reply_objection", "winning_copy", "playbook"],
}


def sanitize_memory_text(raw: str) -> str:
    """Strip any accidental secret/credential patterns and cap to compact length."""
    cleaned = raw.strip()
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned[:600]


def sanitize_fts5_query(raw_query: str) -> str:
    """Tokenize and double-quote query terms so URLs, hyphens, and dots never break FTS5 MATCH."""
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", raw_query)
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens[:10]:
        low = tok.lower()
        if low in {"and", "or", "not", "near"} or low in seen:
            continue
        seen.add(low)
        escaped = tok.replace('"', "")
        deduped.append(f'"{escaped}"')
    return " OR ".join(deduped)


class MemoryRagService:
    """Zero-external-DB persistent qualitative memory with hybrid BM25 + cosine RRF."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        embedding_client: EmbeddingClient,
    ) -> None:
        self._uow_factory = uow_factory
        self._embedder = embedding_client

    async def ingest(
        self,
        *,
        memory_type: str,
        author_agent: str,
        content_text: str,
        domain: str | None = None,
        entity_type: str | None = None,
        entity_id: int | None = None,
        importance: int = 5,
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        clean_text = sanitize_memory_text(content_text)
        if not clean_text:
            raise ValueError("Memory content cannot be empty")
        norm_domain = canonical_domain(domain) if domain else None
        content_hash = hashlib.sha256(
            f"{memory_type}|{norm_domain or ''}|{clean_text.lower()}".encode()
        ).hexdigest()

        async with self._uow_factory() as uow:
            existing = await uow.agents.get_memory_by_hash(content_hash)
            if existing is not None:
                await uow.agents.bump_memory_importance(
                    int(existing["id"]), max(int(existing["importance"]), importance)
                )
                await uow.commit()
                return existing

        vec, model_name = await self._embedder.embed(clean_text)
        blob = pack_vector(vec) if vec is not None else None
        expires_at = (utcnow() + timedelta(days=ttl_days)) if ttl_days else None

        # Near-duplicate semantic check (>= 0.92 cosine within same domain & memory_type)
        if vec is not None and model_name is not None:
            async with self._uow_factory() as uow:
                candidates = await uow.agents.list_memory_candidates(
                    domain=norm_domain,
                    memory_types=[memory_type],
                    limit=60,
                )
            for cand in candidates:
                if cand.get("embedding_model") != model_name or not cand.get("embedding_blob"):
                    continue
                cand_vec = unpack_vector(cand["embedding_blob"])
                if len(cand_vec) == len(vec) and cosine_similarity(vec, cand_vec) >= 0.92:
                    async with self._uow_factory() as uow:
                        await uow.agents.bump_memory_importance(
                            int(cand["id"]), max(int(cand["importance"]), importance)
                        )
                        await uow.commit()
                    return cand

        async with self._uow_factory() as uow:
            created = await uow.agents.insert_memory_chunk(
                memory_type=memory_type,
                author_agent=author_agent,
                domain=norm_domain,
                entity_type=entity_type,
                entity_id=entity_id,
                content_text=clean_text,
                content_hash=content_hash,
                embedding_blob=blob,
                embedding_model=model_name,
                importance=importance,
                expires_at=expires_at,
            )
            await uow.commit()
            return created

    async def retrieve(
        self,
        *,
        query: str,
        agent_slug: str = "atlas",
        domain: str | None = None,
        top_k: int = 5,
        max_tokens: int = 400,
    ) -> list[dict[str, Any]]:
        norm_domain = canonical_domain(domain) if domain else None
        allowed_types = _ROLE_ALLOWED_MEMORY_TYPES.get(agent_slug.lower())
        fts_q = sanitize_fts5_query(f"{query} {norm_domain or ''}")

        async with self._uow_factory() as uow:
            candidates = await uow.agents.list_memory_candidates(
                domain=norm_domain,
                memory_types=allowed_types,
                limit=250,
            )
            fts_ids = await uow.agents.fts5_search_ids(fts_q, limit=40) if fts_q else []

        if not candidates:
            return []

        bm25_rank = {mid: idx + 1 for idx, mid in enumerate(fts_ids)}
        q_vec, q_model = await self._embedder.embed(query)

        vec_scores: list[tuple[int, float]] = []
        if q_vec is not None and q_model is not None:
            for cand in candidates:
                if cand.get("embedding_model") != q_model or not cand.get("embedding_blob"):
                    continue
                cand_vec = unpack_vector(cand["embedding_blob"])
                if len(cand_vec) == len(q_vec):
                    vec_scores.append((int(cand["id"]), cosine_similarity(q_vec, cand_vec)))
            vec_scores.sort(key=lambda x: x[1], reverse=True)
        vec_rank = {mid: idx + 1 for idx, (mid, _) in enumerate(vec_scores)}

        now = utcnow()
        scored: list[tuple[float, dict[str, Any]]] = []
        for cand in candidates:
            mid = int(cand["id"])
            rrf = 0.0
            if mid in bm25_rank:
                rrf += 1.0 / (60.0 + bm25_rank[mid])
            if mid in vec_rank:
                rrf += 1.0 / (60.0 + vec_rank[mid])
            if rrf == 0.0:
                # Mild fallback score for high-importance domain matches when query has few tokens
                rrf = 0.005 if (norm_domain and cand.get("domain") == norm_domain) else 0.001

            imp_weight = 0.6 + (int(cand.get("importance") or 5) / 10.0)
            created_at = cand.get("created_at") or now
            age_days = max(0.0, (now - created_at).total_seconds() / 86400.0)
            recency_weight = 1.0 / (1.0 + (age_days / 60.0))
            scored.append((rrf * imp_weight * recency_weight, cand))

        scored.sort(key=lambda x: x[0], reverse=True)

        packed: list[dict[str, Any]] = []
        used_tokens = 0
        for score, cand in scored:
            if len(packed) >= top_k:
                break
            est_tokens = max(12, len(str(cand["content_text"])) // 4)
            if used_tokens + est_tokens > max_tokens and packed:
                break
            used_tokens += est_tokens
            item = {k: v for k, v in cand.items() if k != "embedding_blob"}
            item["rag_score"] = round(score, 5)
            packed.append(item)

        if packed:
            async with self._uow_factory() as uow:
                await uow.agents.record_memory_access([int(x["id"]) for x in packed])
                await uow.commit()
        return packed

    async def format_memory_block(
        self,
        *,
        query: str,
        agent_slug: str,
        domain: str | None = None,
        max_tokens: int = 400,
    ) -> str:
        items = await self.retrieve(
            query=query,
            agent_slug=agent_slug,
            domain=domain,
            top_k=5,
            max_tokens=max_tokens,
        )
        if not items:
            return ""
        lines = ["RELEVANT LONG-TERM MEMORIES:"]
        for it in items:
            dom = f" [{it['domain']}]" if it.get("domain") else ""
            lines.append(f"- ({it['memory_type']}{dom}) {it['content_text']}")
        return "\n".join(lines)

    async def prune_expired(self, *, max_per_domain: int = 25) -> int:
        async with self._uow_factory() as uow:
            deleted = await uow.agents.prune_expired_memories(max_per_domain=max_per_domain)
            await uow.commit()
            return deleted
