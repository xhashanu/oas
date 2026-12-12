"""Pluggable local-first embedding client (fastembed ONNX / Ollama / Gemini / OpenAI / none)."""

from __future__ import annotations

import array
import importlib
import math
from typing import Any

import httpx

from oas.config import Settings
from oas.observability import get_logger

logger = get_logger(__name__)


def pack_vector(vec: list[float]) -> bytes:
    arr = array.array("f", vec)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity using numpy when available, else pure-Python array('f')."""
    if not a or not b or len(a) != len(b):
        return 0.0
    try:
        np = importlib.import_module("numpy")
        va = np.asarray(a, dtype=np.float32)
        vb = np.asarray(b, dtype=np.float32)
        denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
        return float(np.dot(va, vb) / denom) if denom > 0 else 0.0
    except Exception:
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        denom = na * nb
        return (dot / denom) if denom > 0 else 0.0


class EmbeddingClient:
    """Optional local-first embedding generator with zero-dependency FTS5 fallback."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._fastembed_model: Any | None = None
        self._fastembed_failed = False

    @property
    def active_provider(self) -> str:
        return (self._settings.memory_embedding_provider or "none").strip().lower()

    @property
    def active_model_name(self) -> str | None:
        prov = self.active_provider
        if prov == "fastembed":
            return "fastembed:BAAI/bge-small-en-v1.5"
        if prov == "ollama":
            return "ollama:nomic-embed-text"
        if prov == "gemini":
            return "gemini:text-embedding-004"
        if prov == "openai":
            return "openai:text-embedding-3-small"
        return None

    async def embed(self, text: str) -> tuple[list[float] | None, str | None]:
        clean = text.strip()
        if not clean:
            return None, None
        prov = self.active_provider
        if prov == "none":
            return None, None

        if prov == "fastembed":
            vec = self._embed_fastembed(clean)
            if vec is not None:
                return vec, self.active_model_name
            return None, None

        if prov == "ollama":
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        "http://127.0.0.1:11434/api/embeddings",
                        json={"model": "nomic-embed-text", "prompt": clean},
                    )
                    resp.raise_for_status()
                    emb = resp.json().get("embedding")
                    if isinstance(emb, list) and emb:
                        return [float(x) for x in emb], self.active_model_name
            except Exception as exc:
                logger.debug("ollama_embed_fallback_to_fts5", error=str(exc))
            return None, None

        if prov == "openai":
            api_key = (
                self._settings.llm_api_key.get_secret_value().strip()
                if self._settings.llm_api_key is not None
                else ""
            )
            if not api_key:
                return None, None
            base_url = (self._settings.llm_base_url or "https://api.openai.com/v1").rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        f"{base_url}/embeddings",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={"model": "text-embedding-3-small", "input": clean},
                    )
                    resp.raise_for_status()
                    items = resp.json().get("data") or []
                    if items and isinstance(items[0], dict):
                        emb = items[0].get("embedding")
                        if isinstance(emb, list) and emb:
                            return [float(x) for x in emb], self.active_model_name
            except Exception as exc:
                logger.debug("openai_embed_fallback_to_fts5", error=str(exc))
            return None, None

        if prov == "gemini":
            api_key = (
                self._settings.llm_api_key.get_secret_value().strip()
                if self._settings.llm_api_key is not None
                else ""
            )
            if not api_key:
                return None, None
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:embedContent?key={api_key}",
                        json={"content": {"parts": [{"text": clean}]}},
                    )
                    resp.raise_for_status()
                    emb = (resp.json().get("embedding") or {}).get("values")
                    if isinstance(emb, list) and emb:
                        return [float(x) for x in emb], self.active_model_name
            except Exception as exc:
                logger.debug("gemini_embed_fallback_to_fts5", error=str(exc))
            return None, None

        return None, None

    def _embed_fastembed(self, text: str) -> list[float] | None:
        if self._fastembed_failed:
            return None
        try:
            if self._fastembed_model is None:
                fe = importlib.import_module("fastembed")
                self._fastembed_model = fe.TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
            vecs = list(self._fastembed_model.embed([text]))
            if vecs:
                return [float(x) for x in vecs[0]]
        except Exception as exc:
            self._fastembed_failed = True
            logger.debug("fastembed_unavailable_using_fts5_fallback", error=str(exc))
        return None
