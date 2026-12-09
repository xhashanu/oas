"""Sellbird-inspired obfuscation decoders, domain pattern engine, and 4-tier email verifier."""

from __future__ import annotations

import asyncio
import html
import re
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

import dns.asyncresolver
import dns.exception
import httpx
from pydantic import BaseModel

from oas.db.models import utcnow
from oas.domain.enums import EmailVerificationStatus
from oas.domain.errors import TransientVerificationError

if TYPE_CHECKING:
    from oas.infra.redis_client import EventBusClient

_RFC_EMAIL_RE = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_TEXT_EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\b")
_CF_HREF_RE = re.compile(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]{4,})")
_CF_DATA_RE = re.compile(r"data-cfemail=[\"']([0-9a-fA-F]{4,})[\"']", re.IGNORECASE)
_DEOBF_AT_RE = re.compile(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", re.IGNORECASE)
_DEOBF_DOT_RE = re.compile(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", re.IGNORECASE)
_HONORIFICS = frozenset({"dr", "prof", "mr", "mrs", "ms", "sir", "phd", "md"})

TRAP_ROLE_PREFIXES = frozenset(
    {
        "noreply",
        "no-reply",
        "no_reply",
        "donotreply",
        "do-not-reply",
        "do_not_reply",
        "mailer-daemon",
        "abuse",
        "postmaster",
        "hostmaster",
        "bounce",
        "bounces",
        "unsubscribe",
        "privacy",
    }
)

DISPOSABLE_DOMAINS = frozenset(
    {
        "10minutemail.com",
        "10minutemail.net",
        "20minutemail.com",
        "burnermail.io",
        "discard.email",
        "disposablemail.com",
        "dispostable.com",
        "dropmail.me",
        "emailondeck.com",
        "fakeinbox.com",
        "getairmail.com",
        "getnada.com",
        "guerrillamail.biz",
        "guerrillamail.com",
        "guerrillamail.de",
        "guerrillamail.info",
        "guerrillamail.net",
        "guerrillamail.org",
        "harakirimail.com",
        "inboxkitten.com",
        "jetable.org",
        "mailcatch.com",
        "maildrop.cc",
        "mailforspam.com",
        "mailinator.com",
        "mailinator.net",
        "mailinator.org",
        "mailnesia.com",
        "mintemail.com",
        "mohmal.com",
        "mytemp.email",
        "nada.email",
        "sharklasers.com",
        "spam4.me",
        "spamgourmet.com",
        "temp-mail.io",
        "temp-mail.org",
        "tempail.com",
        "tempinbox.com",
        "tempmail.com",
        "tempmail.de",
        "tempmail.net",
        "tempmailo.com",
        "throwawaymail.com",
        "trashmail.com",
        "trashmail.de",
        "trashmail.net",
        "yopmail.com",
        "yopmail.fr",
        "yopmail.net",
    }
)


def normalize_email(raw: str) -> str:
    return raw.strip().lower()


def decode_cloudflare_email(encoded_hex: str) -> str | None:
    """Decode Cloudflare /cdn-cgi/l/email-protection XOR hex string."""
    cleaned = encoded_hex.strip()
    if len(cleaned) < 4 or len(cleaned) % 2 != 0:
        return None
    try:
        key = int(cleaned[:2], 16)
        raw_bytes = bytes(
            int(cleaned[i : i + 2], 16) ^ key for i in range(2, len(cleaned), 2)
        )
        decoded = normalize_email(raw_bytes.decode("utf-8", errors="ignore"))
    except ValueError:
        return None
    if decoded.startswith("mailto:"):
        decoded = decoded[7:].split("?", 1)[0].strip()
    if _RFC_EMAIL_RE.fullmatch(decoded):
        return decoded
    return None


def deobfuscate_emails_from_html(raw_html: str) -> list[str]:
    """Extract emails hidden via Cloudflare XOR hex, HTML entities, or [at]/(dot) markers."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(addr: str | None) -> None:
        if not addr:
            return
        norm = normalize_email(addr)
        if not _RFC_EMAIL_RE.fullmatch(norm):
            return
        if norm not in seen:
            seen.add(norm)
            found.append(norm)

    for match in _CF_HREF_RE.finditer(raw_html):
        _add(decode_cloudflare_email(match.group(1)))
    for match in _CF_DATA_RE.finditer(raw_html):
        _add(decode_cloudflare_email(match.group(1)))

    unescaped = html.unescape(raw_html)
    normalized = _DEOBF_DOT_RE.sub(".", _DEOBF_AT_RE.sub("@", unescaped))
    for match in _TEXT_EMAIL_RE.finditer(normalized):
        _add(match.group(1))
    return found


def split_person_name(full_name: str | None) -> tuple[str, str] | None:
    """Extract normalized lowercase (first, last) tokens from a contact's name."""
    if not full_name:
        return None
    tokens = [
        re.sub(r"[^a-z0-9]", "", tok.lower())
        for tok in full_name.strip().split()
    ]
    cleaned = [t for t in tokens if t and t not in _HONORIFICS]
    if len(cleaned) < 2:
        return None
    return cleaned[0], cleaned[-1]


def infer_email_pattern(full_name: str | None, email: str) -> str | None:
    """Infer a domain's naming convention from a known (name, email) pair."""
    parts = split_person_name(full_name)
    norm = normalize_email(email)
    if parts is None or "@" not in norm:
        return None
    first, last = parts
    local = norm.split("@", 1)[0]
    f = first[0]
    l_init = last[0]
    candidates: list[tuple[str, str]] = [
        (f"{first}.{last}", "{first}.{last}"),
        (f"{first}{last}", "{first}{last}"),
        (f"{first}_{last}", "{first}_{last}"),
        (f"{first}-{last}", "{first}-{last}"),
        (f"{f}.{last}", "{f}.{last}"),
        (f"{f}{last}", "{f}{last}"),
        (f"{last}.{first}", "{last}.{first}"),
        (f"{first}.{l_init}", "{first}.{l}"),
        (first, "{first}"),
    ]
    for expected_local, pattern in candidates:
        if local == expected_local:
            return pattern
    return None


def generate_pattern_candidate(full_name: str | None, domain: str, pattern: str) -> str | None:
    """Synthesize a candidate email address from a learned domain pattern."""
    parts = split_person_name(full_name)
    clean_domain = domain.strip().lower().lstrip(".")
    if parts is None or "." not in clean_domain:
        return None
    first, last = parts
    mapping = {
        "{first}.{last}": f"{first}.{last}",
        "{first}{last}": f"{first}{last}",
        "{first}_{last}": f"{first}_{last}",
        "{first}-{last}": f"{first}-{last}",
        "{f}.{last}": f"{first[0]}.{last}",
        "{f}{last}": f"{first[0]}{last}",
        "{last}.{first}": f"{last}.{first}",
        "{first}.{l}": f"{first}.{last[0]}",
        "{first}": first,
    }
    local = mapping.get(pattern)
    if not local:
        return None
    candidate = f"{local}@{clean_domain}"
    return candidate if _RFC_EMAIL_RE.fullmatch(candidate) else None


def classify_mx_provider(mx_hosts: list[str]) -> str:
    """Identify upstream mail host provider from MX hostnames."""
    joined = " ".join(h.lower().rstrip(".") for h in mx_hosts)
    if any(tok in joined for tok in ("aspmx.l.google.com", "googlemail.com", ".google.com")):
        return "google_workspace"
    if any(tok in joined for tok in (".mail.protection.outlook.com", ".outlook.com")):
        return "microsoft_365"
    if any(tok in joined for tok in ("pphosted.com", "mimecast.com", "barracudanetworks.com")):
        return "proofpoint_mimecast"
    if any(tok in joined for tok in ("zoho.com", "zohomail.com")):
        return "zoho"
    if "messagingengine.com" in joined:
        return "fastmail"
    return "custom" if mx_hosts else "none"


async def resolve_mx_records(domain: str) -> tuple[list[str], str]:
    """Resolve MX hostnames via dnspython, falling back to A/AAAA implicit MX."""
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = 5.0
    try:
        answers = await resolver.resolve(domain, "MX")
        pairs = sorted(
            ((int(getattr(r, "preference", 10)), str(r.exchange).rstrip(".")) for r in answers),
            key=lambda item: item[0],
        )
        hosts = [host for _pref, host in pairs if host and host != "."]
        if hosts:
            return hosts, classify_mx_provider(hosts)
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.exception.DNSException):
        pass

    for rtype in ("A", "AAAA"):
        try:
            answers = await resolver.resolve(domain, rtype)
            if len(answers) > 0:
                return [domain], "implicit_a"
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.exception.DNSException):
            continue
    return [], "none"


@dataclass(frozen=True)
class SmtpProbeOutcome:
    """Outcome of a keyless control-checked SMTP RCPT TO probe."""

    status: EmailVerificationStatus | None
    is_catch_all: bool | None
    detail: str


async def _read_smtp_reply(reader: asyncio.StreamReader, timeout: float) -> tuple[int, str]:
    lines: list[str] = []
    code = 0
    while True:
        raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").strip()
        lines.append(line)
        if len(line) >= 3 and line[:3].isdigit():
            code = int(line[:3])
            if len(line) == 3 or line[3:4] != "-":
                break
        else:
            break
    return code, " | ".join(lines)


async def probe_smtp_control(
    email: str,
    mx_host: str,
    *,
    helo_domain: str = "toolbox24.org",
    timeout: float = 6.0,
) -> SmtpProbeOutcome:
    """Run keyless control-checked SMTP RCPT TO probe (random non-existent control vs target)."""
    domain = email.split("@", 1)[1]
    ctrl_addr = f"oas-ctrl-{uuid.uuid4().hex[:12]}@{domain}"
    writer: asyncio.StreamWriter | None = None
    try:
        reader, conn_writer = await asyncio.wait_for(
            asyncio.open_connection(mx_host, 25),
            timeout=timeout,
        )
        writer = conn_writer
        banner_code, banner_txt = await _read_smtp_reply(reader, timeout)
        if banner_code != 220:
            return SmtpProbeOutcome(None, None, f"smtp_banner_{banner_code}: {banner_txt[:120]}")

        for cmd in (f"EHLO {helo_domain}\r\n", "MAIL FROM:<>\r\n"):
            conn_writer.write(cmd.encode("ascii"))
            await conn_writer.drain()
            code, msg = await _read_smtp_reply(reader, timeout)
            if code >= 400:
                return SmtpProbeOutcome(None, None, f"smtp_handshake_{code}: {msg[:120]}")

        conn_writer.write(f"RCPT TO:<{ctrl_addr}>\r\n".encode("ascii"))
        await conn_writer.drain()
        ctrl_code, ctrl_msg = await _read_smtp_reply(reader, timeout)
        if ctrl_code == 250:
            return SmtpProbeOutcome(
                EmailVerificationStatus.RISKY,
                True,
                f"smtp_control_accepted_catch_all ({ctrl_code})",
            )

        conn_writer.write(f"RCPT TO:<{email}>\r\n".encode("ascii"))
        await conn_writer.drain()
        target_code, target_msg = await _read_smtp_reply(reader, timeout)

        conn_writer.write(b"QUIT\r\n")
        await conn_writer.drain()

        if target_code == 250 and ctrl_code in {550, 551, 553}:
            return SmtpProbeOutcome(
                EmailVerificationStatus.VERIFIED,
                False,
                "smtp_control_rejected_target_accepted",
            )
        if target_code in {550, 551, 553}:
            return SmtpProbeOutcome(
                EmailVerificationStatus.INVALID,
                False,
                f"smtp_target_rejected ({target_code}: {target_msg[:120]})",
            )
        return SmtpProbeOutcome(
            None, None, f"smtp_inconclusive (ctrl={ctrl_code}, target={target_code}: {ctrl_msg[:60]})"
        )
    except Exception as exc:
        return SmtpProbeOutcome(None, None, f"smtp_probe_error: {type(exc).__name__}")
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


_GENERIC_ROLE_LOCALS = frozenset(
    {
        "info",
        "support",
        "admin",
        "administrator",
        "contact",
        "hello",
        "sales",
        "office",
        "team",
        "webmaster",
        "help",
        "media",
        "press",
        "feedback",
    }
)
_SOURCE_BASE_SCORES: dict[str, float] = {
    "manual": 1.0,
    "mailto": 0.95,
    "contact_page": 0.85,
    "page_text": 0.75,
    "v1_import": 0.60,
    "pattern_guess": 0.40,
    "role_fallback": 0.20,
    "unknown": 0.50,
}
_MX_PROVIDER_SCORES: dict[str, float] = {
    "google_workspace": 1.0,
    "microsoft_365": 1.0,
    "fastmail": 0.90,
    "zoho": 0.90,
    "proofpoint_mimecast": 0.78,
    "custom": 0.75,
    "implicit_a": 0.45,
    "none": 0.0,
}


def compute_deliverability_score(
    email: str,
    *,
    status: EmailVerificationStatus = EmailVerificationStatus.GUESS,
    contact_source: str | None = None,
    contact_confidence: float | None = None,
    contact_name: str | None = None,
    mx_provider: str | None = None,
    is_catch_all: bool | None = None,
    pattern_confidence: float | None = None,
) -> float:
    """Compute composite deliverability score in [0.0, 1.0] from source, MX, pattern, and catch-all signals."""
    norm = normalize_email(email)
    if status == EmailVerificationStatus.INVALID or not norm or "@" not in norm:
        return 0.0
    if mx_provider == "none":
        return 0.0

    local_part = norm.split("@", 1)[0]
    src_key = (contact_source or "unknown").strip().lower()
    src_base = _SOURCE_BASE_SCORES.get(src_key, 0.50)
    if contact_confidence is not None and contact_confidence > 0.0:
        clamped_conf = max(0.0, min(1.0, float(contact_confidence)))
        src_signal = (src_base * 0.65) + (clamped_conf * 0.35)
    else:
        src_signal = src_base

    mx_key = (mx_provider or "custom").strip().lower()
    mx_signal = _MX_PROVIDER_SCORES.get(mx_key, 0.70)

    pat_conf = max(0.0, min(1.0, float(pattern_confidence or 0.0)))
    if contact_name and infer_email_pattern(contact_name, norm) is not None:
        pat_conf = max(pat_conf, 0.85)

    role_penalty = 0.10 if local_part in _GENERIC_ROLE_LOCALS else 0.0

    score = (0.40 * src_signal) + (0.38 * mx_signal) + (0.12 * pat_conf) - role_penalty

    if is_catch_all is False:
        score += 0.04
    elif is_catch_all is True:
        score -= 0.08

    if status == EmailVerificationStatus.VERIFIED:
        score = max(0.85, score + 0.20)
    elif status == EmailVerificationStatus.RISKY:
        score = min(0.72, score + 0.02)
    elif status == EmailVerificationStatus.GUESS:
        if is_catch_all is True:
            score = min(0.62, score)
        elif src_key == "pattern_guess":
            score = min(0.68, score)

    return round(max(0.0, min(1.0, score)), 4)


class VerificationResult(BaseModel):
    """Normalized result produced across all email verification tiers."""

    email: str
    status: EmailVerificationStatus
    provider: str
    mx_provider: str | None = None
    is_catch_all: bool | None = None
    deliverability_score: float = 0.0
    detail: str
    checked_at: datetime
    cached: bool = False


class ExternalVerifierAdapter(Protocol):
    """Protocol for Tier 2 paid/credit email verification providers."""

    name: str

    async def verify(self, email: str, *, mx_provider: str | None = None) -> VerificationResult:
        ...


class ZeroBounceAdapter:
    """ZeroBounce v2 single-email validator (preferred for M365 & Google Workspace)."""

    name = "zerobounce"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def verify(self, email: str, *, mx_provider: str | None = None) -> VerificationResult:
        client = self._http or httpx.AsyncClient(timeout=15.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://api.zerobounce.net/v2/validate",
                params={"api_key": self._api_key, "email": email, "ip_address": ""},
            )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise TransientVerificationError(
                    f"ZeroBounce transient HTTP {resp.status_code}"
                )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        except TransientVerificationError:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientVerificationError(f"ZeroBounce network error: {exc}") from exc
        finally:
            if close_after:
                await client.aclose()

        raw_status = str(data.get("status") or "").strip().lower()
        sub_status = str(data.get("sub_status") or "").strip().lower()
        is_catch_all: bool | None = None
        if raw_status == "valid":
            mapped = EmailVerificationStatus.VERIFIED
            is_catch_all = sub_status == "accept_all"
        elif raw_status == "catch-all":
            mapped = EmailVerificationStatus.RISKY
            is_catch_all = True
        elif raw_status in {"invalid", "spamtrap", "abuse", "do_not_mail"}:
            mapped = EmailVerificationStatus.INVALID
        else:
            mapped = EmailVerificationStatus.GUESS

        return VerificationResult(
            email=email,
            status=mapped,
            provider=self.name,
            mx_provider=mx_provider or (str(data.get("smtp_provider")) if data.get("smtp_provider") else None),
            is_catch_all=is_catch_all,
            detail=f"zerobounce:{raw_status}" + (f":{sub_status}" if sub_status else ""),
            checked_at=utcnow(),
        )


class ReoonAdapter:
    """Reoon Email Verifier API v1 (power mode)."""

    name = "reoon"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def verify(self, email: str, *, mx_provider: str | None = None) -> VerificationResult:
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://emailverifier.reoon.com/api/v1/verify",
                params={"email": email, "key": self._api_key, "mode": "power"},
            )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise TransientVerificationError(f"Reoon transient HTTP {resp.status_code}")
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        except TransientVerificationError:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientVerificationError(f"Reoon network error: {exc}") from exc
        finally:
            if close_after:
                await client.aclose()

        raw_status = str(data.get("status") or "").strip().lower()
        is_catch_all = bool(data.get("is_catch_all")) if "is_catch_all" in data else None
        is_safe = data.get("is_safe_to_send")
        is_disposable = bool(data.get("is_disposable"))

        if is_disposable or raw_status in {"invalid", "disposable", "spamtrap"}:
            mapped = EmailVerificationStatus.INVALID
        elif raw_status == "catch_all" or is_catch_all is True:
            mapped = EmailVerificationStatus.RISKY
            is_catch_all = True
        elif raw_status in {"safe", "valid"} and is_safe is not False:
            mapped = EmailVerificationStatus.VERIFIED
        elif raw_status in {"role_account", "inbox_full"}:
            mapped = EmailVerificationStatus.RISKY
        else:
            mapped = EmailVerificationStatus.GUESS

        return VerificationResult(
            email=email,
            status=mapped,
            provider=self.name,
            mx_provider=mx_provider,
            is_catch_all=is_catch_all,
            detail=f"reoon:{raw_status}",
            checked_at=utcnow(),
        )


class EmailVerifyIoAdapter:
    """EmailVerify.io validation API adapter."""

    name = "emailverify"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def verify(self, email: str, *, mx_provider: str | None = None) -> VerificationResult:
        client = self._http or httpx.AsyncClient(timeout=15.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://api.emailverify.io/v1/validate",
                params={"key": self._api_key, "email": email},
            )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise TransientVerificationError(
                    f"EmailVerify.io transient HTTP {resp.status_code}"
                )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        except TransientVerificationError:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientVerificationError(f"EmailVerify.io network error: {exc}") from exc
        finally:
            if close_after:
                await client.aclose()

        raw_status = str(data.get("status") or data.get("result") or "").strip().lower()
        sub_status = str(data.get("sub_status") or data.get("subresult") or "").strip().lower()
        is_catch_all = bool(data.get("is_catch_all")) if "is_catch_all" in data else None
        is_disposable = bool(data.get("is_disposable"))

        if is_disposable or raw_status in {"invalid", "do_not_mail"}:
            mapped = EmailVerificationStatus.INVALID
        elif is_catch_all is True or raw_status in {"catch_all", "catch-all", "risky"}:
            mapped = EmailVerificationStatus.RISKY
            is_catch_all = True
        elif raw_status in {"valid", "safe"}:
            mapped = EmailVerificationStatus.VERIFIED
        else:
            mapped = EmailVerificationStatus.GUESS

        return VerificationResult(
            email=email,
            status=mapped,
            provider=self.name,
            mx_provider=mx_provider,
            is_catch_all=is_catch_all,
            detail=f"emailverify:{raw_status}" + (f":{sub_status}" if sub_status else ""),
            checked_at=utcnow(),
        )


MxResolverFn = Callable[[str], Awaitable[tuple[list[str], str]]]
SmtpProbeFn = Callable[[str, str], Awaitable[SmtpProbeOutcome]]


class MxProbeLimiter:
    """Rate-limit per-MX-host SMTP control probes to avoid triggering tarpits/greylisting."""

    def __init__(
        self,
        *,
        bus: EventBusClient | None = None,
        min_interval_seconds: float = 1.5,
        greylist_base_backoff_seconds: float = 60.0,
        greylist_max_backoff_seconds: float = 1800.0,
    ) -> None:
        self._bus = bus
        self._min_interval = max(0.0, float(min_interval_seconds))
        self._base_backoff = max(5.0, float(greylist_base_backoff_seconds))
        self._max_backoff = max(self._base_backoff, float(greylist_max_backoff_seconds))
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._next_allowed: dict[str, float] = {}
        self._backoff_until: dict[str, float] = {}
        self._backoff_strikes: dict[str, int] = {}

    async def is_backed_off(self, mx_host: str) -> bool:
        """Return True if `mx_host` is currently in transient greylist cooldown."""
        key = mx_host.strip().lower() or "default"
        if self._backoff_until.get(key, 0.0) > time.monotonic():
            return True
        if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
            try:
                raw = await self._bus._redis.get(f"oas:politeness:mx:{key}")  # noqa: SLF001
                if raw is not None and float(raw) > time.time():
                    return True
            except Exception:
                pass
        return False

    async def record_transient_failure(
        self, mx_host: str, *, smtp_code: int | None = None
    ) -> float:
        """Record a 421/450/451/452 greylist response and apply exponential backoff."""
        _ = smtp_code
        key = mx_host.strip().lower() or "default"
        strikes = min(6, self._backoff_strikes.get(key, 0) + 1)
        self._backoff_strikes[key] = strikes
        delay = float(min(self._max_backoff, self._base_backoff * (2 ** (strikes - 1))))
        self._backoff_until[key] = time.monotonic() + delay
        if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
            try:
                await self._bus._redis.set(  # noqa: SLF001
                    f"oas:politeness:mx:{key}",
                    str(time.time() + delay),
                    ex=max(10, int(delay) + 5),
                )
            except Exception:
                pass
        return float(delay)

    async def acquire(self, mx_host: str) -> None:
        """Wait if needed until probing `mx_host` is permitted."""
        key = mx_host.strip().lower() or "default"
        if await self.is_backed_off(key):
            raise TransientVerificationError(
                f"SMTP probe for MX host '{key}' is in greylist backoff cooldown"
            )
        if self._min_interval <= 0:
            return
        async with self._locks[key]:
            now = time.monotonic()
            next_ts = self._next_allowed.get(key, 0.0)
            if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
                try:
                    raw = await self._bus._redis.get(f"oas:mx_probe:next:{key}")  # noqa: SLF001
                    if raw is not None:
                        wall_wait = float(raw) - time.time()
                        if wall_wait > 0:
                            next_ts = max(next_ts, now + wall_wait)
                except Exception:
                    pass
            wait_sec = next_ts - now
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            self._next_allowed[key] = time.monotonic() + self._min_interval
            if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
                try:
                    await self._bus._redis.set(  # noqa: SLF001
                        f"oas:mx_probe:next:{key}",
                        str(time.time() + self._min_interval),
                        ex=max(5, int(self._min_interval) + 5),
                    )
                except Exception:
                    pass


class EmailVerifier:
    """Stateless 4-tier waterfall orchestrator (Hygiene -> MX/Probe -> Tier 2 APIs)."""

    def __init__(
        self,
        *,
        reoon_api_key: str | None = None,
        zerobounce_api_key: str | None = None,
        emailverify_api_key: str | None = None,
        smtp_control_probe: bool = False,
        http_client: httpx.AsyncClient | None = None,
        mx_resolver: MxResolverFn | None = None,
        smtp_prober: SmtpProbeFn | None = None,
        mx_limiter: MxProbeLimiter | None = None,
    ) -> None:
        self._smtp_control_probe = smtp_control_probe
        self._mx_resolver = mx_resolver or resolve_mx_records
        self._smtp_prober = smtp_prober or probe_smtp_control
        self._mx_limiter = mx_limiter
        self._adapters: dict[str, ExternalVerifierAdapter] = {}
        if zerobounce_api_key:
            self._adapters["zerobounce"] = ZeroBounceAdapter(
                zerobounce_api_key, http_client=http_client
            )
        if reoon_api_key:
            self._adapters["reoon"] = ReoonAdapter(reoon_api_key, http_client=http_client)
        if emailverify_api_key:
            self._adapters["emailverify"] = EmailVerifyIoAdapter(
                emailverify_api_key, http_client=http_client
            )

    @property
    def configured_api_providers(self) -> list[str]:
        return [name for name in ("zerobounce", "reoon", "emailverify") if name in self._adapters]

    def check_local_hygiene(self, email: str) -> VerificationResult | None:
        """Tier 0 local syntax, disposable domain, and trap-prefix screening."""
        norm = normalize_email(email)
        if not norm or len(norm) > 254 or "@" not in norm:
            return VerificationResult(
                email=norm,
                status=EmailVerificationStatus.INVALID,
                provider="local_hygiene",
                detail="invalid_syntax",
                checked_at=utcnow(),
            )
        local_part, domain = norm.split("@", 1)
        if not local_part or len(local_part) > 64 or not _RFC_EMAIL_RE.fullmatch(norm):
            return VerificationResult(
                email=norm,
                status=EmailVerificationStatus.INVALID,
                provider="local_hygiene",
                detail="invalid_rfc5322_syntax",
                checked_at=utcnow(),
            )
        if domain in DISPOSABLE_DOMAINS:
            return VerificationResult(
                email=norm,
                status=EmailVerificationStatus.INVALID,
                provider="local_hygiene",
                detail="disposable_domain",
                checked_at=utcnow(),
            )
        if local_part in TRAP_ROLE_PREFIXES:
            return VerificationResult(
                email=norm,
                status=EmailVerificationStatus.INVALID,
                provider="local_hygiene",
                detail=f"trap_role_prefix:{local_part}",
                checked_at=utcnow(),
            )
        return None

    async def check_mx_and_probe(self, email: str) -> tuple[VerificationResult | None, list[str], str]:
        """Tier 1 keyless MX + provider identification + optional SMTP control probe."""
        norm = normalize_email(email)
        domain = norm.split("@", 1)[1]
        mx_hosts, mx_provider = await self._mx_resolver(domain)
        if not mx_hosts or mx_provider == "none":
            return (
                VerificationResult(
                    email=norm,
                    status=EmailVerificationStatus.INVALID,
                    provider="keyless_mx",
                    mx_provider="none",
                    is_catch_all=False,
                    detail="no_mx_or_a_records",
                    checked_at=utcnow(),
                ),
                mx_hosts,
                mx_provider,
            )

        if (
            self._smtp_control_probe
            and mx_provider not in {"google_workspace", "microsoft_365", "proofpoint_mimecast", "implicit_a"}
        ):
            if self._mx_limiter is not None:
                if await self._mx_limiter.is_backed_off(mx_hosts[0]):
                    return None, mx_hosts, mx_provider
                await self._mx_limiter.acquire(mx_hosts[0])
            probe = await self._smtp_prober(norm, mx_hosts[0])
            if self._mx_limiter is not None and probe.status is None:
                detail_low = (probe.detail or "").lower()
                for transient_code in (421, 450, 451, 452):
                    if f"={transient_code}" in detail_low or f"_{transient_code}" in detail_low:
                        await self._mx_limiter.record_transient_failure(
                            mx_hosts[0], smtp_code=transient_code
                        )
                        break
            if probe.status is not None:
                return (
                    VerificationResult(
                        email=norm,
                        status=probe.status,
                        provider="keyless_mx_probe",
                        mx_provider=mx_provider,
                        is_catch_all=probe.is_catch_all,
                        detail=probe.detail,
                        checked_at=utcnow(),
                    ),
                    mx_hosts,
                    mx_provider,
                )

        return None, mx_hosts, mx_provider

    def _ordered_api_adapters(self, mx_provider: str) -> list[ExternalVerifierAdapter]:
        if mx_provider in {"google_workspace", "microsoft_365"}:
            order = ("zerobounce", "reoon", "emailverify")
        else:
            order = ("reoon", "zerobounce", "emailverify")
        return [self._adapters[name] for name in order if name in self._adapters]

    async def verify_external_api(
        self, email: str, *, mx_provider: str
    ) -> VerificationResult | None:
        """Tier 2 external verification waterfall with provider routing by MX host."""
        adapters = self._ordered_api_adapters(mx_provider)
        if not adapters:
            return None

        last_transient: TransientVerificationError | None = None
        for adapter in adapters:
            try:
                return await adapter.verify(email, mx_provider=mx_provider)
            except TransientVerificationError as exc:
                last_transient = exc
                continue
        if last_transient is not None:
            raise last_transient
        return None
