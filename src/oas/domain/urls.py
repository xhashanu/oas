"""Shared URL and domain canonicalization helpers for deduplication and ingestion."""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING_PARAM_PREFIXES = ("utm_", "_hs", "hsa_", "icid", "oly_")
_TRACKING_PARAM_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "source",
        "igshid",
        "yclid",
    }
)


def canonical_domain(raw_host_or_url: str) -> str:
    """Normalize a URL or hostname to lowercase domain without port or leading www."""
    raw = raw_host_or_url.strip()
    if not raw:
        return ""
    if "://" in raw:
        host = (urlparse(raw).hostname or "").strip().lower()
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip().lower()
    host = host.rstrip(".")
    if host.startswith("www.") and len(host) > 4:
        host = host[4:]
    return host


def _is_tracking_param(key: str) -> bool:
    low = key.strip().lower()
    if low in _TRACKING_PARAM_EXACT:
        return True
    return any(low.startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)


def clean_url(raw_url: str) -> str:
    """
    Normalize a URL for storage without breaking http://-only sites:
    - lowercases scheme & host, drops default :80/:443 ports
    - strips #fragment and tracking query parameters (utm_*, fbclid, gclid, etc.)
    - sorts remaining query parameters deterministically and ensures non-empty path
    """
    raw = raw_url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return raw

    scheme = parsed.scheme.lower()
    host = parsed.hostname.lower().rstrip(".")
    port = parsed.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    else:
        netloc = f"[{host}]" if ":" in host else host

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/") or "/"

    kept_params = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not _is_tracking_param(k)
    ]
    kept_params.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(kept_params, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def canonical_url_key(raw_url: str) -> str:
    """
    Produce a scheme/www/trailing-slash/tracking-agnostic canonical key string for deduplication.
    E.g., http://www.Example.com/res/?utm_source=x#top == https://example.com/res
    """
    cleaned = clean_url(raw_url)
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if not parsed.hostname:
        return cleaned.lower()
    host = canonical_domain(parsed.hostname)
    port = parsed.port
    scheme = parsed.scheme.lower()
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host_part = f"{host}:{port}"
    else:
        host_part = host
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    return f"{host_part}{path}?{parsed.query}" if parsed.query else f"{host_part}{path}"


def compute_prospect_canonical_key(target_url: str, broken_url: str | None) -> str:
    """Compute SHA-256 deduplication key across canonicalized (target_url, broken_url)."""
    t_key = canonical_url_key(target_url)
    b_key = canonical_url_key(broken_url) if broken_url else ""
    raw = f"{t_key}|{b_key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
