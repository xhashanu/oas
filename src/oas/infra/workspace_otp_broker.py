"""Scoped parent-side Google Workspace email OTP & magic-link broker for sandboxed browser runs."""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import hmac
import html
import json
import quopri
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

from oas.db.uow import UoWFactory
from oas.domain.enums import GMAIL_READONLY_SCOPE, AccountRole, AccountStatus
from oas.domain.errors import SSRFBlockedError
from oas.domain.urls import canonical_domain
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.http_safe import resolve_and_validate_host, validate_http_url
from oas.observability import get_logger

logger = get_logger(__name__)

DEFAULT_AUTH_ALLOWED_DOMAINS: tuple[str, ...] = (
    "auth0.com",
    "clerk.com",
    "clerk.accounts.dev",
    "supabase.co",
    "firebaseapp.com",
    "accounts.google.com",
    "login.microsoftonline.com",
    "okta.com",
    "magic.link",
    "stytch.com",
    "workos.com",
    "amazoncognito.com",
    "sendgrid.net",
    "postmarkapp.com",
    "pstmrk.it",
    "mailgun.org",
    "amazonses.com",
    "awstrack.me",
    "mandrillapp.com",
)
TRUSTED_AUTH_AND_ESP_DOMAINS = DEFAULT_AUTH_ALLOWED_DOMAINS

_JUNK_URL_RE = re.compile(
    r"(^mailto:|unsubscribe|opt-out|optout|privacy|terms|help|support|"
    r"twitter\.com|x\.com|linkedin\.com|facebook\.com|instagram\.com|"
    r"\.(png|jpg|jpeg|gif|svg|webp|woff2?|ttf|css|ico)(\?|$))",
    re.IGNORECASE,
)
_ANCHOR_SCORE_RE = re.compile(
    r"(verify|confirm|activate|sign\s*in|log\s*in|complete registration|magic\s*link|accept invite)",
    re.IGNORECASE,
)
_URL_PATH_SCORE_RE = re.compile(
    r"(/verify|/confirm|/activate|/auth|/magic|[?&](token|code|key)=)",
    re.IGNORECASE,
)

_OTP_KEYWORDS = (
    "code",
    "otp",
    "verify",
    "verification",
    "passcode",
    "pin",
    "confirm",
    "token",
    "one-time",
    "security",
    "login",
    "sign in",
    "sign-in",
)
_LINK_HINT_RE = re.compile(
    r"(verify|confirm|activate|validate|magic|auth|login|signin|sign-in|token|otp|email)",
    re.IGNORECASE,
)
_OTP_CANDIDATE_RE = re.compile(r"(?<![#0-9A-Za-z])([A-Za-z0-9]{4,8})(?![0-9A-Za-z])")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_HEX_COLOR_PREFIX_RE = re.compile(r"#\s*$")


def _strip_html_for_otp(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "head", "noscript"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


def _extract_links_from_html(html_text: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html_text, "html.parser")
    links: list[tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        text = anchor.get_text(" ", strip=True)
        if href.lower().startswith(("http://", "https://")):
            links.append((href, text))
    return links


def _domain_matches(host: str, allowed_domains: set[str]) -> bool:
    clean = host.strip().lower().removeprefix("www.")
    if not clean:
        return False
    for allowed in allowed_domains:
        base = allowed.strip().lower().removeprefix("www.").lstrip("*.")
        if not base:
            continue
        if clean == base or clean.endswith(f".{base}"):
            return True
    return False


def _extract_email_addrs(header_val: str) -> set[str]:
    if not header_val:
        return set()
    return {
        addr.strip().lower()
        for _, addr in email.utils.getaddresses([header_val])
        if addr and "@" in addr
    }


def _parse_internal_date_ms(msg: dict[str, Any]) -> int | None:
    raw = msg.get("internal_date_ms")
    if isinstance(raw, int) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    date_hdr = str(msg.get("date") or "").strip()
    if date_hdr:
        try:
            dt = email.utils.parsedate_to_datetime(date_hdr)
            return int(dt.timestamp() * 1000)
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def extract_otp_code(text: str) -> str | None:
    """Extract a 4-8 character verification OTP code near verification keywords."""
    if not text:
        return None
    collapsed = re.sub(r"\s+", " ", text)
    lowered = collapsed.lower()
    best_score = -1
    best_code: str | None = None

    for match in _OTP_CANDIDATE_RE.finditer(collapsed):
        token = match.group(1)
        start, end = match.span(1)
        prefix = collapsed[max(0, start - 6) : start]
        if _HEX_COLOR_PREFIX_RE.search(prefix) or prefix.lower().endswith("0x"):
            continue

        # Require at least one digit so normal English words are ignored
        if not any(ch.isdigit() for ch in token):
            continue

        # Exclude calendar years 2020-2035
        if token.isdigit() and len(token) == 4 and 2020 <= int(token) <= 2035:
            continue

        window_start = max(0, start - 80)
        window_end = min(len(lowered), end + 80)
        window = lowered[window_start:window_end]

        matched_kws = [kw for kw in _OTP_KEYWORDS if kw in window]
        if not matched_kws:
            continue

        score = len(matched_kws) * 10
        if token.isdigit() and len(token) in {6, 4, 5, 8}:
            score += 20
        elif token.isdigit():
            score += 10
        if len(token) == 6:
            score += 5

        if score > best_score:
            best_score = score
            best_code = token

    return best_code


def _decode_email_part(raw: str) -> str:
    if not raw:
        return ""
    if "=\n" in raw or "=3D" in raw or "=3d" in raw:
        try:
            raw = quopri.decodestring(raw.encode("utf-8", errors="replace")).decode(
                "utf-8", errors="replace"
            )
        except Exception:
            pass
    return html.unescape(raw)


def extract_verification_links(
    body_text: str,
    body_html: str | None,
) -> list[tuple[str, str | None]]:
    """Extract & deterministically score verification/magic links as (url, label) without fetching."""
    candidates: list[tuple[int, str, str | None]] = []
    seen: set[str] = set()

    clean_html = _decode_email_part(body_html) if body_html else ""
    clean_text = _decode_email_part(body_text) if body_text else ""

    if clean_html:
        for href, anchor_text in _extract_links_from_html(clean_html):
            if href in seen or _JUNK_URL_RE.search(href):
                continue
            seen.add(href)
            score = 0
            if _ANCHOR_SCORE_RE.search(anchor_text):
                score += 18
            elif _LINK_HINT_RE.search(anchor_text):
                score += 10
            if _URL_PATH_SCORE_RE.search(href):
                score += 15
            elif _LINK_HINT_RE.search(href):
                score += 8
            if score >= 8:
                candidates.append((score, href, anchor_text or None))

    if clean_text:
        for match in _URL_RE.finditer(clean_text):
            url = match.group(0).rstrip(".,;:")
            if url in seen or _JUNK_URL_RE.search(url):
                continue
            seen.add(url)
            ctx = clean_text[max(0, match.start() - 80) : min(len(clean_text), match.end() + 80)]
            score = 0
            if _URL_PATH_SCORE_RE.search(url):
                score += 15
            elif _LINK_HINT_RE.search(url):
                score += 8
            if _ANCHOR_SCORE_RE.search(ctx):
                score += 12
            elif _LINK_HINT_RE.search(ctx):
                score += 6
            if score >= 8:
                candidates.append((score, url, None))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [(url, label) for _, url, label in candidates[:10]]


def extract_verification_urls(body_text: str, body_html: str | None) -> list[str]:
    """Extract candidate verification/magic links ordered by relevance without fetching them."""
    return [url for url, _ in extract_verification_links(body_text, body_html)]


@dataclass
class ResolvedOtpAccount:
    """Non-secret Workspace account descriptor used for OTP retrieval."""

    account_id: int
    label: str
    email_address: str


@dataclass
class OtpBrokerSession:
    """Mutable per-run state for an ephemeral WorkspaceOtpBroker session."""

    action_id: int
    account: ResolvedOtpAccount
    target_domain: str
    allowed_domains: set[str]
    auth_allowed_domains: set[str]
    bearer_token: str
    started_at_epoch: float
    max_polls: int = 10
    max_hits: int = 2
    polls_used: int = 0
    hits_returned: int = 0
    seen_message_ids: set[str] = field(default_factory=set)
    events: list[dict[str, Any]] = field(default_factory=list)


class WorkspaceOtpBroker:
    """Scoped parent-side broker that polls Google Workspace Gmail for portal OTPs & magic links."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        gmail_client: WorkspaceApiClient,
        auth_allowed_domains: tuple[str, ...] = DEFAULT_AUTH_ALLOWED_DOMAINS,
    ) -> None:
        self._uow_factory = uow_factory
        self._gmail = gmail_client
        self._auth_allowed_domains = {d.lower() for d in auth_allowed_domains}

    async def resolve_otp_account(
        self,
        *,
        preferred_label: str | None = None,
        support_email: str | None = None,
    ) -> ResolvedOtpAccount | None:
        """Resolve Workspace account: explicit label -> BrandKit support_email -> outreach/both fallback."""
        async with self._uow_factory() as uow:
            accounts = await uow.workspaces.list_all()

        eligible: list[Any] = []
        for acct in accounts:
            if acct.status != AccountStatus.ACTIVE.value:
                continue
            if acct.account_role not in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}:
                continue
            try:
                scopes = set(json.loads(acct.scopes_json or "[]"))
            except ValueError:
                scopes = set()
            if GMAIL_READONLY_SCOPE not in scopes:
                continue
            eligible.append(acct)

        if not eligible:
            return None

        if preferred_label and preferred_label.strip():
            want_label = preferred_label.strip().lower()
            for acct in eligible:
                if acct.label.strip().lower() == want_label:
                    return ResolvedOtpAccount(
                        account_id=acct.id,
                        label=acct.label,
                        email_address=acct.email_address,
                    )

        if support_email and support_email.strip():
            want_email = support_email.strip().lower()
            for acct in eligible:
                if acct.email_address.strip().lower() == want_email:
                    return ResolvedOtpAccount(
                        account_id=acct.id,
                        label=acct.label,
                        email_address=acct.email_address,
                    )

        first = eligible[0]
        return ResolvedOtpAccount(
            account_id=first.id,
            label=first.label,
            email_address=first.email_address,
        )

    def _sender_or_content_matches_domain(
        self,
        *,
        msg: dict[str, Any],
        plain_body: str,
        session: OtpBrokerSession,
    ) -> bool:
        from_addrs = _extract_email_addrs(str(msg.get("from") or ""))
        for addr in from_addrs:
            sender_dom = addr.split("@", 1)[-1].lower()
            if _domain_matches(sender_dom, session.allowed_domains | session.auth_allowed_domains):
                return True

        target_base = session.target_domain.lower().removeprefix("www.")
        haystack = f"{msg.get('subject') or ''} {plain_body}".lower()
        return bool(target_base and target_base in haystack)

    def _recipient_matches(self, msg: dict[str, Any], target_email: str) -> bool:
        want = target_email.strip().lower()
        if not want:
            return True
        delivered = _extract_email_addrs(str(msg.get("delivered_to") or ""))
        to_addrs = _extract_email_addrs(str(msg.get("to") or ""))
        combined = delivered | to_addrs
        if not combined:
            return True
        if want in combined:
            return True
        local, _, dom = want.partition("@")
        # Support plus-addressed variants (e.g., team+portal@domain.com)
        for addr in combined:
            a_local, _, a_dom = addr.partition("@")
            if a_dom == dom and a_local.split("+", 1)[0] == local:
                return True
        return False

    async def poll_once(
        self,
        session: OtpBrokerSession,
        *,
        hint: str = "",
        initial_delay_seconds: int = 0,
    ) -> dict[str, Any]:
        """Execute one bounded, spam-aware Gmail poll for an active OTP broker session."""
        if session.polls_used >= session.max_polls:
            session.events.append({"event": "otp_poll_cap_reached", "polls_used": session.polls_used})
            return {
                "found": False,
                "kind": None,
                "value": None,
                "message_id": None,
                "cap_reached": True,
                "error": f"OTP poll limit ({session.max_polls}) reached for this session",
            }
        if session.hits_returned >= session.max_hits:
            return {
                "found": False,
                "kind": None,
                "value": None,
                "message_id": None,
                "cap_reached": True,
                "error": f"OTP hit limit ({session.max_hits}) reached for this session",
            }

        if session.polls_used == 0 and initial_delay_seconds > 0:
            await asyncio.sleep(initial_delay_seconds)

        session.polls_used += 1
        session.events.append(
            {
                "event": "otp_polled",
                "attempt": session.polls_used,
                "hint": hint[:80] if hint else None,
            }
        )

        listing = await self._gmail.gmail_list_threads(
            session.account.account_id,
            folder="all",
            query="in:anywhere newer_than:1d",
            max_results=15,
            bypass_cache=True,
            include_spam_trash=True,
        )
        min_internal_ms = int((session.started_at_epoch - 60.0) * 1000)

        for thread_stub in list(listing.get("threads") or [])[:10]:
            tid = str(thread_stub.get("id") or "")
            if not tid:
                continue
            thread = await self._gmail.gmail_get_thread_formatted(session.account.account_id, tid)
            for msg in reversed(list(thread.get("messages") or [])):
                msg_id = str(msg.get("id") or "")
                if not msg_id or msg_id in session.seen_message_ids:
                    continue

                internal_ms = _parse_internal_date_ms(msg)
                if internal_ms is not None and internal_ms < min_internal_ms:
                    continue

                if not self._recipient_matches(msg, session.account.email_address):
                    continue

                body_html = msg.get("body_html")
                stripped_html = _strip_html_for_otp(body_html) if isinstance(body_html, str) else ""
                plain_body = str(msg.get("body_text") or "").strip()
                combined_text = "\n".join(p for p in (plain_body, stripped_html) if p)

                if not self._sender_or_content_matches_domain(
                    msg=msg,
                    plain_body=combined_text,
                    session=session,
                ):
                    continue

                otp_code = extract_otp_code(f"{msg.get('subject') or ''} {combined_text}")
                scored_links = extract_verification_links(
                    plain_body, body_html if isinstance(body_html, str) else None
                )
                valid_verify_url: str | None = None
                valid_link_label: str | None = None
                valid_verify_host: str | None = None
                off_domain_url: str | None = None
                off_domain_host: str | None = None

                for candidate_url, link_label in scored_links:
                    try:
                        norm_url, host, port = validate_http_url(candidate_url)
                        await resolve_and_validate_host(host, port)
                    except SSRFBlockedError:
                        continue
                    dom = canonical_domain(norm_url) or host.lower()
                    if _domain_matches(dom, session.allowed_domains | session.auth_allowed_domains):
                        valid_verify_url = norm_url
                        valid_link_label = link_label
                        valid_verify_host = host.lower()
                        break
                    if off_domain_url is None:
                        off_domain_url = norm_url
                        off_domain_host = dom

                if otp_code or valid_verify_url:
                    session.seen_message_ids.add(msg_id)
                    session.hits_returned += 1
                    if otp_code and valid_verify_url:
                        kind = "both"
                    elif otp_code:
                        kind = "otp_code"
                    else:
                        kind = "verify_url"
                    session.events.append(
                        {
                            "event": f"{kind}_received",
                            "message_id": msg_id,
                            "host": valid_verify_host,
                        }
                    )
                    return {
                        "found": True,
                        "kind": kind,
                        "otp_code": otp_code,
                        "verify_url": valid_verify_url,
                        "link_label": valid_link_label,
                        "verify_host": valid_verify_host,
                        "value": otp_code or valid_verify_url,
                        "message_id": msg_id,
                        "cap_reached": False,
                    }

                if off_domain_url:
                    session.seen_message_ids.add(msg_id)
                    session.hits_returned += 1
                    session.events.append(
                        {
                            "event": "off_domain_verify_url",
                            "message_id": msg_id,
                            "host": off_domain_host,
                        }
                    )
                    return {
                        "found": True,
                        "kind": "off_domain_verify_url",
                        "otp_code": None,
                        "verify_url": off_domain_url,
                        "link_label": None,
                        "verify_host": off_domain_host,
                        "value": off_domain_url,
                        "message_id": msg_id,
                        "cap_reached": False,
                    }

        return {
            "found": False,
            "kind": None,
            "value": None,
            "message_id": None,
            "cap_reached": False,
        }

    @asynccontextmanager
    async def run_session(
        self,
        *,
        action_id: int,
        account: ResolvedOtpAccount,
        target_domain: str,
        extra_allowed_domains: list[str] | None = None,
        initial_delay_seconds: int = 8,
        max_polls: int = 10,
        max_hits: int = 2,
    ) -> AsyncIterator[tuple[str, str, OtpBrokerSession]]:
        """Start an ephemeral 127.0.0.1 HTTP OTP callback server scoped to a single browser run."""
        allowed = {target_domain.strip().lower()}
        for dom in extra_allowed_domains or []:
            clean = dom.strip().lower().lstrip("*.")
            if clean:
                allowed.add(clean)

        session = OtpBrokerSession(
            action_id=action_id,
            account=account,
            target_domain=target_domain.strip().lower(),
            allowed_domains=allowed,
            auth_allowed_domains=set(self._auth_allowed_domains),
            bearer_token=secrets.token_urlsafe(32),
            started_at_epoch=time.time(),
            max_polls=max_polls,
            max_hits=max_hits,
        )

        async def _handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            status_line = "400 Bad Request"
            body: dict[str, Any] = {"error": "bad_request"}
            try:
                raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
                head_text = raw_head.decode("utf-8", errors="replace")
                lines = head_text.split("\r\n")
                req_parts = lines[0].split(" ")
                method = req_parts[0].upper() if req_parts else ""
                path = req_parts[1] if len(req_parts) > 1 else ""
                headers: dict[str, str] = {}
                for h_line in lines[1:]:
                    if ":" in h_line:
                        k, v = h_line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()

                auth_header = headers.get("authorization", "")
                supplied_token = (
                    auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
                )
                if not hmac.compare_digest(supplied_token, session.bearer_token):
                    status_line = "401 Unauthorized"
                    body = {"error": "unauthorized"}
                elif method != "POST" or path != "/internal/otp/poll":
                    status_line = "404 Not Found"
                    body = {"error": "not_found"}
                else:
                    content_len = min(16384, max(0, int(headers.get("content-length") or 0)))
                    raw_body = (
                        await asyncio.wait_for(reader.readexactly(content_len), timeout=5.0)
                        if content_len > 0
                        else b"{}"
                    )
                    try:
                        payload = json.loads(raw_body.decode("utf-8", errors="replace"))
                    except ValueError:
                        payload = {}
                    hint = str(payload.get("hint") or "") if isinstance(payload, dict) else ""
                    delay = initial_delay_seconds if session.polls_used == 0 else 0
                    body = await self.poll_once(
                        session,
                        hint=hint,
                        initial_delay_seconds=delay,
                    )
                    status_line = "200 OK"
            except Exception as exc:
                logger.warning(
                    "workspace_otp_broker_request_failed",
                    action_id=action_id,
                    error=str(exc),
                )
                status_line = "500 Internal Server Error"
                body = {"found": False, "error": "broker_error"}
            finally:
                encoded = json.dumps(body).encode("utf-8")
                resp = (
                    f"HTTP/1.1 {status_line}\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(encoded)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + encoded
                writer.write(resp)
                with contextlib.suppress(Exception):
                    await writer.drain()
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

        server = await asyncio.start_server(_handle_client, host="127.0.0.1", port=0)
        sock = server.sockets[0]
        port = int(sock.getsockname()[1])
        broker_url = f"http://127.0.0.1:{port}/internal/otp/poll"
        try:
            yield broker_url, session.bearer_token, session
        finally:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
