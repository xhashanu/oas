"""Async Google Workspace Gmail API transport, token vault lock, and RFC 8058/3464 MIME helpers."""

from __future__ import annotations

import asyncio
import base64
import email.parser
import email.policy
import hashlib
import json
import re
import time
from datetime import UTC, datetime, timedelta
from email.message import Message
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, parseaddr, parsedate_to_datetime
from typing import Any

import httpx
import jwt

from oas.config import Settings, validate_display_name
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_READONLY_SCOPE,
    CALENDAR_SCOPE,
    DRIVE_READONLY_SCOPE,
    GMAIL_MODIFY_SCOPE,
    GMAIL_READONLY_SCOPE,
    SHEETS_READONLY_SCOPE,
    SHEETS_SCOPE,
    AccountAuthType,
    AccountStatus,
)
from oas.domain.errors import (
    ExternalRateLimitError,
    NotFoundError,
    PolicyDeniedError,
    ValidationError,
    WorkspaceAuthError,
)
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.infra.redis_client import EventBusClient
from oas.infra.vault import VaultCrypto
from oas.observability import get_logger

logger = get_logger(__name__)

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
SHEETS_API_BASE = "https://sheets.googleapis.com/v4"
MAX_DECODED_BODY_BYTES = 256 * 1024

_HEADER_INJECTION_RE = re.compile(r"[\r\n]")
_DSN_STATUS_RE = re.compile(r"(?:^|\n)\s*Status:\s*([0-9]+\.[0-9]+\.[0-9]+)", re.IGNORECASE)
_DSN_ACTION_RE = re.compile(r"(?:^|\n)\s*Action:\s*([a-zA-Z_-]+)", re.IGNORECASE)
_DSN_FINAL_RECIP_RE = re.compile(
    r"(?:^|\n)\s*Final-Recipient:\s*[^;]*;\s*([^\r\n]+)", re.IGNORECASE
)
_DSN_DIAG_RE = re.compile(
    r"(?:^|\n)\s*Diagnostic-Code:\s*([^\r\n]+(?:\r?\n[ \t]+[^\r\n]+)*)", re.IGNORECASE
)
_DSN_ORIG_MSGID_RE = re.compile(
    r"(?:^|\n)\s*(?:Original-Message-ID|Message-ID):\s*(<[^>\r\n]+>)", re.IGNORECASE
)


def _sanitize_header_value(value: str, field_name: str) -> str:
    if _HEADER_INJECTION_RE.search(value):
        raise ValueError(f"Header '{field_name}' must not contain CR or LF characters")
    return value.strip()


def build_mime_raw(
    *,
    from_name: str,
    from_email: str,
    to_email: str,
    subject: str,
    body_text: str,
    body_html: str | None,
    message_id: str,
    unsubscribe_url: str | None = None,
    unsubscribe_email: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> str:
    """Construct strict RFC 5322 (and optional RFC 8058) base64url raw Gmail payload."""
    clean_from_name = validate_display_name(from_name)
    clean_from_email = _sanitize_header_value(from_email, "From")
    clean_to_email = _sanitize_header_value(to_email, "To")
    clean_subject = _sanitize_header_value(subject, "Subject")
    clean_msgid = _sanitize_header_value(message_id, "Message-ID")

    msg: Message
    if body_html:
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(body_text, "plain", "utf-8"))
        alt.attach(MIMEText(body_html, "html", "utf-8"))
        msg = alt
    else:
        msg = MIMEText(body_text, "plain", "utf-8")

    msg["From"] = f"{clean_from_name} <{clean_from_email}>"
    msg["To"] = clean_to_email
    msg["Subject"] = clean_subject
    msg["Date"] = formatdate(usegmt=True)
    msg["Message-ID"] = clean_msgid
    if in_reply_to:
        msg["In-Reply-To"] = _sanitize_header_value(in_reply_to, "In-Reply-To")
    if references:
        msg["References"] = _sanitize_header_value(references, "References")

    if unsubscribe_url and unsubscribe_email:
        clean_unsub_url = _sanitize_header_value(unsubscribe_url, "List-Unsubscribe")
        clean_unsub_email = _sanitize_header_value(unsubscribe_email, "List-Unsubscribe")
        # RFC 8058 requires HTTPS URI first and matching List-Unsubscribe-Post header
        msg["List-Unsubscribe"] = (
            f"<{clean_unsub_url}>, <mailto:{clean_unsub_email}?subject=unsubscribe>"
        )
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def build_rfc8058_mime_raw(
    *,
    from_name: str,
    from_email: str,
    to_email: str,
    subject: str,
    body_text: str,
    body_html: str | None,
    message_id: str,
    unsubscribe_url: str,
    unsubscribe_email: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> str:
    """Construct strict RFC 5322 + RFC 8058 base64url raw Gmail payload."""
    return build_mime_raw(
        from_name=from_name,
        from_email=from_email,
        to_email=to_email,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        message_id=message_id,
        unsubscribe_url=unsubscribe_url,
        unsubscribe_email=unsubscribe_email,
        in_reply_to=in_reply_to,
        references=references,
    )


def strip_quoted_reply(text: str) -> str:
    """Strip standard email quote markers to keep reply content concise."""
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if re.match(r"^On .+ wrote:$", stripped):
            break
        if stripped.startswith("-----Original Message-----"):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _extract_plain_body(msg: Message) -> str:
    if msg.is_multipart():
        parts: list[str] = []
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp.lower():
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    parts.append(payload.decode(charset, errors="replace"))
        if parts:
            return "\n".join(parts)
        return ""
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return str(msg.get_payload() or "")


def parse_dsn_bounce(msg: Message) -> dict[str, Any] | None:
    """Parse RFC 3464 multipart/report delivery-status bounce information if present."""
    is_report = msg.get_content_type() == "multipart/report"
    dsn_text = ""
    orig_headers_text = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "message/delivery-status":
            raw = part.get_payload(decode=True)
            if isinstance(raw, bytes):
                dsn_text += raw.decode("utf-8", errors="replace")
            else:
                dsn_text += "\n".join(str(p) for p in part.get_payload() or [])
        elif ctype in {"message/rfc822", "text/rfc822-headers"}:
            raw = part.get_payload(decode=True)
            if isinstance(raw, bytes):
                orig_headers_text += raw.decode("utf-8", errors="replace")
            else:
                orig_headers_text += str(part.get_payload() or "")

    if not dsn_text and not is_report:
        return None
    if not dsn_text:
        dsn_text = _extract_plain_body(msg)

    status_match = _DSN_STATUS_RE.search(dsn_text)
    action_match = _DSN_ACTION_RE.search(dsn_text)
    recip_match = _DSN_FINAL_RECIP_RE.search(dsn_text)
    diag_match = _DSN_DIAG_RE.search(dsn_text)
    orig_msgid_match = _DSN_ORIG_MSGID_RE.search(dsn_text) or _DSN_ORIG_MSGID_RE.search(
        orig_headers_text
    )

    if not status_match and not action_match:
        return None

    smtp_status = status_match.group(1) if status_match else ""
    action = (action_match.group(1) if action_match else "failed").lower()
    if smtp_status.startswith("5") or action == "failed" and not smtp_status.startswith("4"):
        bounce_type = "hard"
    else:
        bounce_type = "soft"

    return {
        "bounce_type": bounce_type,
        "smtp_status": smtp_status,
        "final_recipient": recip_match.group(1).strip().lower() if recip_match else None,
        "diagnostic": (diag_match.group(1).strip() if diag_match else smtp_status or "delivery failed"),
        "original_message_id": orig_msgid_match.group(1).strip() if orig_msgid_match else None,
    }


def parse_gmail_raw_message(raw_b64url: str, *, gmail_id: str, thread_id: str | None) -> dict[str, Any]:
    """Decode base64url raw RFC 5322 message from Gmail API into structured fields + DSN data."""
    padded = raw_b64url + "=" * (-len(raw_b64url) % 4)
    raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)

    from_addr = parseaddr(str(msg.get("From", "")))[1].strip().lower()
    date_header = msg.get("Date")
    received_at = utcnow()
    if date_header:
        try:
            dt = parsedate_to_datetime(str(date_header))
            received_at = dt.astimezone(UTC).replace(tzinfo=None)
        except (ValueError, TypeError):
            pass

    dsn = parse_dsn_bounce(msg)
    body_text = strip_quoted_reply(_extract_plain_body(msg))
    if not body_text and dsn:
        body_text = str(dsn.get("diagnostic") or "")

    return {
        "gmail_message_id": gmail_id,
        "gmail_thread_id": thread_id,
        "message_id": str(msg.get("Message-ID") or f"<gmail-{gmail_id}@gmail.local>").strip(),
        "in_reply_to": str(msg.get("In-Reply-To")).strip() if msg.get("In-Reply-To") else None,
        "references_header": str(msg.get("References")).strip() if msg.get("References") else None,
        "from_email": from_addr,
        "subject": str(msg.get("Subject") or ""),
        "body_text": body_text,
        "auto_submitted": str(msg.get("Auto-Submitted") or "").lower(),
        "x_autoreply": str(msg.get("X-Autoreply") or msg.get("X-Auto-Response-Suppress") or "").lower(),
        "list_unsubscribe": bool(msg.get("List-Unsubscribe")),
        "precedence": str(msg.get("Precedence") or "").lower(),
        "received_at": received_at,
        "dsn": dsn,
    }


class WorkspaceApiClient:
    """Async Google Workspace API client with cross-process locked token refresh."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        vault: VaultCrypto,
        bus: EventBusClient,
        http_client: httpx.AsyncClient | None = None,
        list_cache_seconds: int | None = None,
        msg_cache_ttl_days: int | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._vault = vault
        self._bus = bus
        self._external_http = http_client
        self._list_cache_seconds = (
            settings.mailbox_list_cache_seconds
            if list_cache_seconds is None
            else list_cache_seconds
        )
        days = settings.gmail_msg_cache_ttl_days if msg_cache_ttl_days is None else msg_cache_ttl_days
        self._msg_cache_ttl_seconds = max(1, days) * 86400

    async def invalidate_mailbox_list_cache(self, account_id: int) -> None:
        """Clear short-lived thread list cache entries for account_id."""
        async with self._uow_factory() as uow:
            await uow.api_cache.delete_by_prefix(f"gmail_list:{account_id}:")

    def _client(self) -> httpx.AsyncClient:
        if self._external_http is not None:
            return self._external_http
        return httpx.AsyncClient(timeout=20.0)

    async def get_access_token(
        self, account_id: int, *, force_refresh: bool = False
    ) -> tuple[str, dict[str, Any]]:
        """Public wrapper returning (access_token, account_dict) via single-flight refresh lock."""
        return await self._ensure_access_token(account_id, force_refresh=force_refresh)

    async def _ensure_access_token(
        self, account_id: int, *, force_refresh: bool = False
    ) -> tuple[str, dict[str, Any]]:
        """Obtain a valid access token with cross-process Redis/asyncio lock and double-check."""
        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise WorkspaceAuthError(f"Workspace account #{account_id} not found")
            acct_dict = {col.name: getattr(acct, col.name) for col in acct.__table__.columns}

        creds = self._vault.decrypt_json(acct_dict["encrypted_creds"])
        margin = utcnow() + timedelta(seconds=60)
        expires_at: datetime | None = acct_dict["token_expires_at"]
        if (
            not force_refresh
            and creds.get("access_token")
            and expires_at is not None
            and expires_at > margin
        ):
            return str(creds["access_token"]), acct_dict

        async with self._bus.distributed_lock(f"oas:lock:token:{account_id}", ttl_seconds=15):
            # Double-check after acquiring lock in case another process already refreshed
            async with self._uow_factory() as uow:
                acct = await uow.workspaces.get_by_id(account_id)
                if acct is None:
                    raise WorkspaceAuthError(f"Workspace account #{account_id} not found")
                acct_dict = {col.name: getattr(acct, col.name) for col in acct.__table__.columns}

            creds = self._vault.decrypt_json(acct_dict["encrypted_creds"])
            expires_at = acct_dict["token_expires_at"]
            if (
                not force_refresh
                and creds.get("access_token")
                and expires_at is not None
                and expires_at > utcnow() + timedelta(seconds=60)
            ):
                return str(creds["access_token"]), acct_dict

            refreshed_creds, new_expiry = await self._refresh_google_token(acct_dict, creds)
            encrypted = self._vault.encrypt_json(refreshed_creds)
            async with self._uow_factory() as uow:
                updated = await uow.workspaces.update_fields(
                    account_id,
                    encrypted_creds=encrypted,
                    token_expires_at=new_expiry,
                    status=AccountStatus.ACTIVE.value,
                )
                if updated is not None:
                    acct_dict = {
                        col.name: getattr(updated, col.name) for col in updated.__table__.columns
                    }
            return str(refreshed_creds["access_token"]), acct_dict

    async def _refresh_google_token(
        self, acct: dict[str, Any], creds: dict[str, Any]
    ) -> tuple[dict[str, Any], datetime]:
        auth_type = acct["auth_type"]
        if auth_type == AccountAuthType.OAUTH2_INTERNAL.value:
            refresh_token = creds.get("refresh_token")
            client_id = creds.get("client_id") or self._settings.google_oauth_client_id
            client_secret = creds.get("client_secret") or (
                self._settings.google_oauth_client_secret.get_secret_value()
                if self._settings.google_oauth_client_secret
                else None
            )
            if not refresh_token or not client_id or not client_secret:
                await self._mark_needs_reauth(
                    int(acct["id"]), acct["label"], "Missing OAuth refresh_token or client credentials"
                )
                raise WorkspaceAuthError("Missing OAuth refresh_token or client credentials")

            payload = {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        elif auth_type == AccountAuthType.SERVICE_ACCOUNT_DWD.value:
            scopes = json.loads(acct["scopes_json"])
            now_ts = int(time.time())
            assertion = jwt.encode(
                {
                    "iss": creds["client_email"],
                    "sub": acct["email_address"],
                    "scope": " ".join(scopes),
                    "aud": GOOGLE_TOKEN_URL,
                    "iat": now_ts,
                    "exp": now_ts + 3600,
                },
                creds["private_key"],
                algorithm="RS256",
            )
            payload = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }
        else:
            raise WorkspaceAuthError(f"Unsupported auth_type '{auth_type}'")

        client = self._client()
        close_after = self._external_http is None
        try:
            resp = await client.post(GOOGLE_TOKEN_URL, data=payload)
        finally:
            if close_after:
                await client.aclose()

        if resp.status_code in (400, 401):
            detail = resp.text
            if "invalid_grant" in detail or resp.status_code == 401:
                await self._mark_needs_reauth(int(acct["id"]), acct["label"], detail[:300])
            raise WorkspaceAuthError(f"Google token refresh rejected ({resp.status_code}): {detail[:300]}")
        resp.raise_for_status()

        token_data = resp.json()
        expires_in = int(token_data.get("expires_in", 3600))
        new_expiry = utcnow() + timedelta(seconds=expires_in)
        merged = {
            **creds,
            "access_token": token_data["access_token"],
            # Preserve existing refresh_token if Google omits it on refresh
            "refresh_token": token_data.get("refresh_token") or creds.get("refresh_token"),
        }
        return merged, new_expiry

    async def _mark_needs_reauth(self, account_id: int, label: str, reason: str) -> None:
        async with self._uow_factory() as uow:
            await uow.workspaces.update_fields(account_id, status=AccountStatus.NEEDS_REAUTH.value)
            await uow.outbox.emit(
                "workspace.needs_reauth",
                {"workspace_account_id": account_id, "label": label, "reason": reason},
            )
            await uow.outbox.emit(
                "telegram.alert",
                {
                    "severity": "critical",
                    "title": f"Workspace '{label}' Needs Re-auth",
                    "details": reason,
                },
            )

    async def _request(
        self,
        account_id: int,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | list[tuple[str, Any]] | None = None,
        extra_headers: dict[str, str] | None = None,
        pause_on_rate_limit: bool = True,
    ) -> httpx.Response:
        token, acct = await self._ensure_access_token(account_id)
        client = self._client()
        close_after = self._external_http is None
        req_headers = {"Authorization": f"Bearer {token}", **(extra_headers or {})}
        try:
            resp = await client.request(
                method,
                url,
                headers=req_headers,
                json=json_body,
                params=params,
            )
            if resp.status_code == 401:
                token, acct = await self._ensure_access_token(account_id, force_refresh=True)
                refresh_headers = {"Authorization": f"Bearer {token}", **(extra_headers or {})}
                resp = await client.request(
                    method,
                    url,
                    headers=refresh_headers,
                    json=json_body,
                    params=params,
                )
        finally:
            if close_after:
                await client.aclose()

        if resp.status_code == 429 or (
            resp.status_code == 403
            and any(
                k in resp.text
                for k in ("rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded")
            )
        ):
            if pause_on_rate_limit:
                async with self._uow_factory() as uow:
                    await uow.workspaces.update_fields(account_id, status=AccountStatus.PAUSED.value)
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "critical",
                            "title": f"Workspace '{acct['label']}' Rate-Limited",
                            "details": resp.text[:300],
                        },
                    )
            retry_after = int(resp.headers.get("Retry-After", "300"))
            raise ExternalRateLimitError(
                f"Google API limit exceeded ({resp.status_code}): {resp.text[:200]}",
                retry_after_seconds=retry_after,
            )

        if resp.status_code == 401:
            await self._mark_needs_reauth(account_id, acct["label"], resp.text[:300])
            raise WorkspaceAuthError("Google API returned 401 after token refresh")

        return resp

    async def request_google_api(
        self,
        account_id: int,
        method: str,
        url: str,
        *,
        required_scope: str | None = None,
        accepted_scopes: set[str] | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | list[tuple[str, Any]] | None = None,
        extra_headers: dict[str, str] | None = None,
        pause_on_rate_limit: bool = False,
    ) -> httpx.Response:
        """Execute a scope-gated Google Workspace/Analytics/GSC request with single-flight token refresh."""
        _, acct = await self.get_access_token(account_id)
        self._check_scope(acct, required_scope, accepted_scopes=accepted_scopes)
        return await self._request(
            account_id,
            method,
            url,
            json_body=json_body,
            params=params,
            extra_headers=extra_headers,
            pause_on_rate_limit=pause_on_rate_limit,
        )

    async def send_message(
        self,
        *,
        account_id: int,
        from_name: str,
        from_email: str,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None,
        message_id: str,
        unsubscribe_url: str | None = None,
        unsubscribe_email: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
        gmail_thread_id: str | None = None,
    ) -> dict[str, str]:
        """Send an RFC 5322 (and optional RFC 8058) message via Gmail API users.messages.send."""
        raw_b64 = build_mime_raw(
            from_name=from_name,
            from_email=from_email,
            to_email=to_email,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            message_id=message_id,
            unsubscribe_url=unsubscribe_url,
            unsubscribe_email=unsubscribe_email,
            in_reply_to=in_reply_to,
            references=references,
        )
        body: dict[str, Any] = {"raw": raw_b64}
        if gmail_thread_id:
            body["threadId"] = gmail_thread_id

        resp = await self._request(
            account_id, "POST", f"{GMAIL_API_BASE}/messages/send", json_body=body
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "gmail_message_id": str(data["id"]),
            "gmail_thread_id": str(data.get("threadId") or ""),
        }

    async def get_profile(self, account_id: int) -> dict[str, Any]:
        resp = await self._request(account_id, "GET", f"{GMAIL_API_BASE}/profile")
        resp.raise_for_status()
        return dict(resp.json())

    async def sync_inbox_delta(
        self, *, account_id: int, owner_email: str, start_history_id: str | None
    ) -> dict[str, Any]:
        """Fetch newly received messages since start_history_id (with 404 recovery)."""
        if not start_history_id:
            profile = await self.get_profile(account_id)
            return {
                "new_history_id": str(profile["historyId"]),
                "messages": [],
                "seeded": True,
            }

        message_ids: list[str] = []
        latest_history_id = start_history_id
        page_token: str | None = None
        fallback_needed = False

        while True:
            params: dict[str, Any] = {
                "startHistoryId": start_history_id,
                "historyTypes": "messageAdded",
                "maxResults": 100,
            }
            if page_token:
                params["pageToken"] = page_token
            resp = await self._request(
                account_id, "GET", f"{GMAIL_API_BASE}/history", params=params
            )
            if resp.status_code == 404:
                fallback_needed = True
                break
            resp.raise_for_status()
            data = resp.json()
            if data.get("historyId"):
                latest_history_id = str(data["historyId"])
            for hist in data.get("history", []):
                for added in hist.get("messagesAdded", []):
                    msg_meta = added.get("message", {})
                    labels = set(msg_meta.get("labelIds", []))
                    if "SENT" in labels or "DRAFT" in labels:
                        continue
                    mid = msg_meta.get("id")
                    if mid and mid not in message_ids:
                        message_ids.append(str(mid))
            page_token = data.get("nextPageToken")
            if not page_token:
                break

        if fallback_needed:
            list_resp = await self._request(
                account_id,
                "GET",
                f"{GMAIL_API_BASE}/messages",
                params={"q": "newer_than:7d -in:sent -in:drafts", "maxResults": 50},
            )
            list_resp.raise_for_status()
            for item in list_resp.json().get("messages", []):
                mid = item.get("id")
                if mid and mid not in message_ids:
                    message_ids.append(str(mid))
            profile = await self.get_profile(account_id)
            latest_history_id = str(profile["historyId"])

        parsed_messages: list[dict[str, Any]] = []
        owner_norm = owner_email.strip().lower()
        for mid in message_ids:
            msg_resp = await self._request(
                account_id,
                "GET",
                f"{GMAIL_API_BASE}/messages/{mid}",
                params={"format": "raw"},
            )
            if msg_resp.status_code == 404:
                continue
            msg_resp.raise_for_status()
            msg_json = msg_resp.json()
            if "SENT" in set(msg_json.get("labelIds", [])):
                continue
            parsed = parse_gmail_raw_message(
                msg_json["raw"],
                gmail_id=str(msg_json["id"]),
                thread_id=msg_json.get("threadId"),
            )
            if parsed["from_email"] == owner_norm:
                continue
            parsed_messages.append(parsed)

        return {
            "new_history_id": latest_history_id,
            "messages": parsed_messages,
            "seeded": False,
        }

    # --- Role/Scope-gated Read-Only Workspace Tools for Hermes ---

    def _check_scope(
        self,
        acct: dict[str, Any],
        required_scope: str | None = None,
        *,
        accepted_scopes: set[str] | None = None,
    ) -> None:
        scopes = set(json.loads(acct["scopes_json"]))
        decision = GuardrailPolicyEngine.evaluate(
            "workspace.tool_call",
            PolicyContext(
                account_status=AccountStatus(acct["status"]),
                account_scopes=scopes,
                required_google_scope=required_scope,
                accepted_google_scopes=accepted_scopes or set(),
            ),
            RuntimeConfig(),
        )
        if not decision.allowed:
            raise PolicyDeniedError(decision.code, decision.reason)

    async def gmail_read_thread(self, account_id: int, thread_id: str) -> dict[str, Any]:
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, GMAIL_READONLY_SCOPE)
        resp = await self._request(
            account_id,
            "GET",
            f"{GMAIL_API_BASE}/threads/{thread_id}",
            params={"format": "full"},
        )
        if resp.status_code == 404:
            raise NotFoundError(f"Gmail thread '{thread_id}' not found")
        resp.raise_for_status()
        return dict(resp.json())

    async def gmail_verify_thread_exists(self, account_id: int, thread_id: str) -> None:
        """Verify thread_id exists inside account_id's Gmail mailbox."""
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, GMAIL_READONLY_SCOPE)
        resp = await self._request(
            account_id,
            "GET",
            f"{GMAIL_API_BASE}/threads/{thread_id}",
            params={"format": "minimal"},
        )
        if resp.status_code == 404:
            raise ValidationError(
                f"Gmail thread '{thread_id}' does not belong to Workspace account #{account_id}"
            )
        resp.raise_for_status()

    @staticmethod
    def _headers_map(payload: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for h in payload.get("headers", []):
            name = str(h.get("name") or "").lower()
            if name and name not in out:
                out[name] = str(h.get("value") or "")
        return out

    @staticmethod
    def _decode_b64url_capped(data_b64: str) -> tuple[str, bool]:
        if not data_b64:
            return "", False
        padded = data_b64 + "=" * (-len(data_b64) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        truncated = len(raw) > MAX_DECODED_BODY_BYTES
        if truncated:
            raw = raw[:MAX_DECODED_BODY_BYTES]
        return raw.decode("utf-8", errors="replace"), truncated

    @classmethod
    def _extract_payload_parts(
        cls,
        payload: dict[str, Any],
        plain_chunks: list[str],
        html_chunks: list[str],
        attachments: list[dict[str, Any]],
        truncated_flag: list[bool],
    ) -> None:
        mime_type = str(payload.get("mimeType") or "").lower()
        filename = str(payload.get("filename") or "").strip()
        body = payload.get("body") or {}
        if filename or body.get("attachmentId"):
            attachments.append(
                {
                    "filename": filename or "attachment",
                    "mime_type": mime_type or "application/octet-stream",
                    "size": int(body.get("size") or 0),
                }
            )
            return

        data_b64 = str(body.get("data") or "")
        if data_b64 and mime_type in {"text/plain", "text/html"}:
            text, was_trunc = cls._decode_b64url_capped(data_b64)
            if was_trunc:
                truncated_flag[0] = True
            if mime_type == "text/plain":
                plain_chunks.append(text)
            else:
                html_chunks.append(text)

        for sub in payload.get("parts", []):
            if isinstance(sub, dict):
                cls._extract_payload_parts(
                    sub, plain_chunks, html_chunks, attachments, truncated_flag
                )

    async def gmail_list_threads(
        self,
        account_id: int,
        *,
        folder: str = "inbox",
        query: str | None = None,
        max_results: int = 25,
        page_token: str | None = None,
        bypass_cache: bool = False,
        include_spam_trash: bool = False,
    ) -> dict[str, Any]:
        """List Gmail conversations (threads) with 45s DB cache and bounded metadata hydration."""
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, GMAIL_READONLY_SCOPE)

        norm_query = (query or "").strip()
        sig = (
            f"{folder}|{norm_query}|{max(1, min(max_results, 50))}|"
            f"{page_token or ''}|{int(include_spam_trash)}"
        )
        cache_key = f"gmail_list:{account_id}:{hashlib.sha256(sig.encode('utf-8')).hexdigest()}"
        if bypass_cache:
            await self.invalidate_mailbox_list_cache(account_id)
        elif self._list_cache_seconds > 0:
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, dict):
                return {**cached, "cached": True}

        params: dict[str, Any] = {"maxResults": max(1, min(max_results, 50))}
        if include_spam_trash:
            params["includeSpamTrash"] = "true"
        if folder == "inbox":
            params["labelIds"] = "INBOX"
        elif folder == "sent":
            params["labelIds"] = "SENT"
        if norm_query:
            params["q"] = norm_query
        if page_token:
            params["pageToken"] = page_token

        list_resp = await self._request(
            account_id, "GET", f"{GMAIL_API_BASE}/threads", params=params
        )
        list_resp.raise_for_status()
        list_data = list_resp.json()
        raw_threads = list(list_data.get("threads", []))
        sem = asyncio.Semaphore(5)

        meta_params: list[tuple[str, str]] = [
            ("format", "metadata"),
            ("metadataHeaders", "From"),
            ("metadataHeaders", "To"),
            ("metadataHeaders", "Subject"),
            ("metadataHeaders", "Date"),
        ]

        async def _hydrate(tid: str, fallback_snippet: str) -> dict[str, Any] | None:
            async with sem:
                resp = await self._request(
                    account_id,
                    "GET",
                    f"{GMAIL_API_BASE}/threads/{tid}",
                    params=meta_params,
                )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            tdata = resp.json()
            msgs = list(tdata.get("messages", []))
            if not msgs:
                return None
            latest = msgs[-1]
            headers = self._headers_map(latest.get("payload") or {})
            labels: list[str] = []
            is_unread = False
            for m in msgs:
                m_labels = [str(lb) for lb in m.get("labelIds", [])]
                if "UNREAD" in m_labels:
                    is_unread = True
                for lb in m_labels:
                    if lb not in labels:
                        labels.append(lb)
            return {
                "id": str(tdata.get("id") or tid),
                "from": headers.get("from", ""),
                "to": headers.get("to", ""),
                "subject": headers.get("subject", "(no subject)"),
                "date": headers.get("date", ""),
                "snippet": str(latest.get("snippet") or tdata.get("snippet") or fallback_snippet),
                "message_count": len(msgs),
                "is_unread": is_unread,
                "labels": labels,
            }

        hydrated = await asyncio.gather(
            *(
                _hydrate(str(t["id"]), str(t.get("snippet") or ""))
                for t in raw_threads
                if t.get("id")
            )
        )
        result: dict[str, Any] = {
            "threads": [t for t in hydrated if t is not None],
            "next_page_token": list_data.get("nextPageToken"),
            "result_size_estimate": int(list_data.get("resultSizeEstimate") or len(raw_threads)),
        }
        if self._list_cache_seconds > 0:
            async with self._uow_factory() as uow:
                await uow.api_cache.set(
                    cache_key,
                    namespace="gmail_list",
                    payload=result,
                    ttl_seconds=self._list_cache_seconds,
                )
        return {**result, "cached": False}

    @classmethod
    def _decode_immutable_message(
        cls, msg: dict[str, Any], *, thread_id: str, fallback_subject: str
    ) -> dict[str, Any]:
        payload = msg.get("payload") or {}
        headers = cls._headers_map(payload)
        plain_chunks: list[str] = []
        html_chunks: list[str] = []
        attachments: list[dict[str, Any]] = []
        truncated_flag = [False]
        cls._extract_payload_parts(
            payload, plain_chunks, html_chunks, attachments, truncated_flag
        )
        plain_text = "\n\n".join(c for c in plain_chunks if c).encode("utf-8")[
            :MAX_DECODED_BODY_BYTES
        ].decode("utf-8", errors="replace")
        html_text = "\n".join(c for c in html_chunks if c).encode("utf-8")[
            :MAX_DECODED_BODY_BYTES
        ].decode("utf-8", errors="replace")

        raw_internal_date = str(msg.get("internalDate") or "").strip()
        internal_date_ms = int(raw_internal_date) if raw_internal_date.isdigit() else None

        return {
            "id": str(msg.get("id") or ""),
            "thread_id": str(msg.get("threadId") or thread_id),
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "delivered_to": headers.get("delivered-to", ""),
            "cc": headers.get("cc", ""),
            "subject": headers.get("subject", fallback_subject),
            "date": headers.get("date", ""),
            "internal_date_ms": internal_date_ms,
            "message_id": headers.get("message-id", ""),
            "in_reply_to": headers.get("in-reply-to", ""),
            "references": headers.get("references", ""),
            "snippet": str(msg.get("snippet") or ""),
            "body_text": plain_text,
            "body_html": html_text or None,
            "body_truncated": truncated_flag[0],
            "attachments": attachments,
        }

    async def gmail_get_thread_formatted(self, account_id: int, thread_id: str) -> dict[str, Any]:
        """Return decoded Gmail thread messages, caching immutable payloads by gmail_message_id."""
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, GMAIL_READONLY_SCOPE)
        resp = await self._request(
            account_id,
            "GET",
            f"{GMAIL_API_BASE}/threads/{thread_id}",
            params={"format": "minimal"},
        )
        if resp.status_code == 404:
            raise NotFoundError(f"Gmail thread '{thread_id}' not found")
        resp.raise_for_status()
        raw_thread = dict(resp.json())

        messages: list[dict[str, Any]] = []
        is_unread = False
        thread_subject = "(no subject)"

        for idx, msg_stub in enumerate(raw_thread.get("messages", [])):
            msg_id = str(msg_stub.get("id") or "")
            labels = [str(lb) for lb in msg_stub.get("labelIds", [])]
            if "UNREAD" in labels:
                is_unread = True

            cache_key = f"gmail_msg:{account_id}:{msg_id}"
            decoded: dict[str, Any] | None = None
            if "payload" in msg_stub:
                decoded = self._decode_immutable_message(
                    msg_stub, thread_id=thread_id, fallback_subject=thread_subject
                )
                if msg_id:
                    async with self._uow_factory() as uow:
                        await uow.api_cache.set(
                            cache_key,
                            namespace="gmail_msg",
                            payload=decoded,
                            ttl_seconds=self._msg_cache_ttl_seconds,
                        )
            else:
                if msg_id:
                    async with self._uow_factory() as uow:
                        cached_msg = await uow.api_cache.get(cache_key)
                    if isinstance(cached_msg, dict):
                        decoded = dict(cached_msg)
                if decoded is None:
                    msg_resp = await self._request(
                        account_id,
                        "GET",
                        f"{GMAIL_API_BASE}/messages/{msg_id}",
                        params={"format": "full"},
                    )
                    if msg_resp.status_code == 404:
                        continue
                    msg_resp.raise_for_status()
                    full_msg = dict(msg_resp.json())
                    if not labels:
                        labels = [str(lb) for lb in full_msg.get("labelIds", [])]
                        if "UNREAD" in labels:
                            is_unread = True
                    decoded = self._decode_immutable_message(
                        full_msg, thread_id=thread_id, fallback_subject=thread_subject
                    )
                    if msg_id:
                        async with self._uow_factory() as uow:
                            await uow.api_cache.set(
                                cache_key,
                                namespace="gmail_msg",
                                payload=decoded,
                                ttl_seconds=self._msg_cache_ttl_seconds,
                            )

            if idx == 0 and decoded.get("subject"):
                thread_subject = str(decoded["subject"])

            stub_internal = str(msg_stub.get("internalDate") or "").strip()
            if decoded.get("internal_date_ms") is None and stub_internal.isdigit():
                decoded["internal_date_ms"] = int(stub_internal)

            messages.append(
                {
                    **decoded,
                    "labels": labels,
                    "is_unread": "UNREAD" in labels,
                }
            )

        return {
            "id": str(raw_thread.get("id") or thread_id),
            "subject": thread_subject,
            "is_unread": is_unread,
            "messages": messages,
        }

    async def revoke_google_token(self, token: str) -> dict[str, Any]:
        """Best-effort revoke an OAuth access/refresh token via Google's revocation endpoint."""
        clean = token.strip()
        if not clean:
            return {"revoked": False, "status_code": None, "error": "empty_token"}
        client = self._external_http or httpx.AsyncClient(timeout=10.0)
        close_after = self._external_http is None
        try:
            resp = await client.post(
                GOOGLE_REVOKE_URL,
                data={"token": clean},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            ok = resp.status_code == 200
            if not ok:
                logger.warning(
                    "google_token_revoke_non_200",
                    status_code=resp.status_code,
                    detail=resp.text[:200],
                )
            return {
                "revoked": ok,
                "status_code": resp.status_code,
                "error": None if ok else resp.text[:200],
            }
        except Exception as exc:
            logger.warning("google_token_revoke_failed", error=str(exc))
            return {"revoked": False, "status_code": None, "error": str(exc)[:200]}
        finally:
            if close_after:
                await client.aclose()

    async def gmail_mark_thread_read(
        self, account_id: int, thread_id: str, *, unread: bool = False
    ) -> dict[str, Any]:
        """Toggle UNREAD label on a Gmail thread (requires gmail.modify scope)."""
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, GMAIL_MODIFY_SCOPE)
        body = (
            {"addLabelIds": ["UNREAD"]}
            if unread
            else {"removeLabelIds": ["UNREAD"]}
        )
        resp = await self._request(
            account_id,
            "POST",
            f"{GMAIL_API_BASE}/threads/{thread_id}/modify",
            json_body=body,
        )
        if resp.status_code == 404:
            raise NotFoundError(f"Gmail thread '{thread_id}' not found")
        resp.raise_for_status()
        await self.invalidate_mailbox_list_cache(account_id)
        return {"id": thread_id, "unread": unread}

    async def drive_search(self, account_id: int, query: str, page_size: int = 10) -> list[dict[str, Any]]:
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(acct, DRIVE_READONLY_SCOPE)
        safe_q = query.replace("'", "\\'")
        resp = await self._request(
            account_id,
            "GET",
            f"{DRIVE_API_BASE}/files",
            params={
                "q": f"trashed = false and (name contains '{safe_q}' or fullText contains '{safe_q}')",
                "pageSize": min(page_size, 50),
                "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
            },
        )
        resp.raise_for_status()
        return list(resp.json().get("files", []))

    async def calendar_list_events(
        self,
        account_id: int,
        *,
        time_min: str | None = None,
        time_max: str | None = None,
        max_results: int = 20,
    ) -> list[dict[str, Any]]:
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(
            acct,
            accepted_scopes={CALENDAR_READONLY_SCOPE, CALENDAR_EVENTS_SCOPE, CALENDAR_SCOPE},
        )
        params: dict[str, Any] = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": min(max_results, 100),
        }
        if time_min:
            params["timeMin"] = time_min
        if time_max:
            params["timeMax"] = time_max
        resp = await self._request(
            account_id, "GET", f"{CALENDAR_API_BASE}/calendars/primary/events", params=params
        )
        resp.raise_for_status()
        return list(resp.json().get("items", []))

    async def sheets_read_range(
        self, account_id: int, spreadsheet_id: str, range_a1: str
    ) -> dict[str, Any]:
        _, acct = await self._ensure_access_token(account_id)
        self._check_scope(
            acct,
            accepted_scopes={SHEETS_READONLY_SCOPE, SHEETS_SCOPE},
        )
        resp = await self._request(
            account_id,
            "GET",
            f"{SHEETS_API_BASE}/spreadsheets/{spreadsheet_id}/values/{range_a1}",
        )
        resp.raise_for_status()
        return dict(resp.json())
