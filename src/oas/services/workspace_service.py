"""Google Workspace credential vault, OAuth2 PKCE flow, and DwD account service."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from oas.config import Settings, validate_display_name
from oas.db.models import WorkspaceAccount, utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    ROLE_SCOPE_PRESETS,
    WARMUP_CAPS,
    AccountAuthType,
    AccountRole,
    AccountStatus,
    DraftStatus,
    WarmupPhase,
)
from oas.domain.errors import ConflictError, NotFoundError, ValidationError, WorkspaceAuthError
from oas.infra.gmail_client import GOOGLE_TOKEN_URL, WorkspaceApiClient
from oas.infra.vault import VaultCrypto

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class WorkspaceService:
    """Manage Google Workspace accounts, encrypted Vault tokens, and OAuth/DwD lifecycle."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        vault: VaultCrypto,
        api_client: WorkspaceApiClient,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._vault = vault
        self._api = api_client
        self._external_http = http_client

    @staticmethod
    def _serialize_account(acct: WorkspaceAccount, *, sent_24h: int = 0) -> dict[str, Any]:
        return {
            "id": acct.id,
            "label": acct.label,
            "auth_type": acct.auth_type,
            "account_role": acct.account_role,
            "email_address": acct.email_address,
            "domain": acct.domain,
            "from_name": acct.from_name,
            "scopes": json.loads(acct.scopes_json),
            "warmup_phase": acct.warmup_phase,
            "daily_cap": acct.daily_cap,
            "is_trial_account": acct.is_trial_account,
            "status": acct.status,
            "gmail_history_id": acct.gmail_history_id,
            "token_expires_at": acct.token_expires_at,
            "last_synced_at": acct.last_synced_at,
            "sent_last_24h": sent_24h,
            "created_at": acct.created_at,
            "updated_at": acct.updated_at,
        }

    async def list_accounts(self) -> list[dict[str, Any]]:
        since_24h = utcnow() - timedelta(hours=24)
        async with self._uow_factory() as uow:
            accounts = await uow.workspaces.list_all()
            results: list[dict[str, Any]] = []
            for acct in accounts:
                sent_24h = await uow.outreach.count_sent_since(
                    workspace_account_id=acct.id, since=since_24h
                )
                results.append(self._serialize_account(acct, sent_24h=sent_24h))
            return results

    async def get_account(self, account_id: int) -> dict[str, Any]:
        since_24h = utcnow() - timedelta(hours=24)
        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            sent_24h = await uow.outreach.count_sent_since(
                workspace_account_id=acct.id, since=since_24h
            )
            return self._serialize_account(acct, sent_24h=sent_24h)

    async def create_oauth_account(
        self,
        *,
        label: str,
        email_address: str,
        from_name: str,
        account_role: AccountRole = AccountRole.OUTREACH,
        is_trial_account: bool = False,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Register an Internal OAuth 2.0 workspace slot awaiting browser consent."""
        clean_name = validate_display_name(from_name)
        email_norm = email_address.strip().lower()
        if "@" not in email_norm:
            raise ValidationError("Invalid email_address")
        domain = email_norm.split("@", 1)[1]
        scopes = list(ROLE_SCOPE_PRESETS[account_role])

        # Seed empty placeholder encrypted creds; status starts as needs_reauth until OAuth completes
        encrypted = self._vault.encrypt_json({"pending_oauth": True})
        acct = WorkspaceAccount(
            label=label.strip(),
            auth_type=AccountAuthType.OAUTH2_INTERNAL.value,
            account_role=account_role.value,
            email_address=email_norm,
            domain=domain,
            from_name=clean_name,
            scopes_json=json.dumps(scopes),
            encrypted_creds=encrypted,
            warmup_phase=WarmupPhase.WEEK_1.value,
            daily_cap=WARMUP_CAPS[WarmupPhase.WEEK_1],
            is_trial_account=is_trial_account,
            status=AccountStatus.NEEDS_REAUTH.value,
        )
        async with self._uow_factory() as uow:
            if await uow.workspaces.get_by_label(label.strip()) is not None:
                raise ConflictError(f"Workspace label '{label.strip()}' is already registered")
            if await uow.workspaces.get_by_email(email_norm) is not None:
                raise ConflictError(f"Email '{email_norm}' is already registered")
            created = await uow.workspaces.create(acct)
            serialized = self._serialize_account(created)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace.created",
                entity_type="workspace_account",
                entity_id=created.id,
                after=serialized,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "workspace.updated", "payload": serialized})
        return serialized

    async def create_dwd_account(
        self,
        *,
        label: str,
        email_address: str,
        from_name: str,
        service_account_json: dict[str, Any],
        account_role: AccountRole = AccountRole.OUTREACH,
        is_trial_account: bool = False,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Store an encrypted Service Account DwD credential for headless server-to-server use."""
        if not service_account_json.get("client_email") or not service_account_json.get("private_key"):
            raise ValidationError("Service account JSON must contain 'client_email' and 'private_key'")
        clean_name = validate_display_name(from_name)
        email_norm = email_address.strip().lower()
        domain = email_norm.split("@", 1)[1]
        scopes = list(ROLE_SCOPE_PRESETS[account_role])

        encrypted = self._vault.encrypt_json(
            {
                "client_email": service_account_json["client_email"],
                "private_key": service_account_json["private_key"],
                "token_uri": service_account_json.get("token_uri", GOOGLE_TOKEN_URL),
            }
        )
        acct = WorkspaceAccount(
            label=label.strip(),
            auth_type=AccountAuthType.SERVICE_ACCOUNT_DWD.value,
            account_role=account_role.value,
            email_address=email_norm,
            domain=domain,
            from_name=clean_name,
            scopes_json=json.dumps(scopes),
            encrypted_creds=encrypted,
            warmup_phase=WarmupPhase.WEEK_1.value,
            daily_cap=WARMUP_CAPS[WarmupPhase.WEEK_1],
            is_trial_account=is_trial_account,
            status=AccountStatus.ACTIVE.value,
        )
        async with self._uow_factory() as uow:
            if await uow.workspaces.get_by_label(label.strip()) is not None:
                raise ConflictError(f"Workspace label '{label.strip()}' is already registered")
            if await uow.workspaces.get_by_email(email_norm) is not None:
                raise ConflictError(f"Email '{email_norm}' is already registered")
            created = await uow.workspaces.create(acct)
            serialized = self._serialize_account(created)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace.dwd_created",
                entity_type="workspace_account",
                entity_id=created.id,
                after=serialized,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "workspace.updated", "payload": serialized})
        return serialized

    async def build_oauth_authorize_url(
        self,
        account_id: int,
        *,
        actor_id: str,
    ) -> str:
        """Generate PKCE + single-use state OAuth consent URL with prompt=consent."""
        if not self._settings.google_oauth_client_id or not self._settings.google_oauth_client_secret:
            raise WorkspaceAuthError(
                "OAS_GOOGLE_OAUTH_CLIENT_ID and OAS_GOOGLE_OAUTH_CLIENT_SECRET must be configured"
            )

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            if acct.auth_type != AccountAuthType.OAUTH2_INTERNAL.value:
                raise ValidationError("OAuth URL generation applies only to oauth2_internal accounts")

            state = secrets.token_urlsafe(32)
            code_verifier = secrets.token_urlsafe(64)
            await uow.oauth_states.create_state(
                state=state,
                workspace_account_id=acct.id,
                code_verifier=code_verifier,
                created_by=actor_id,
                expires_at=utcnow() + timedelta(minutes=10),
            )
            scopes = json.loads(acct.scopes_json)
            if "openid" not in scopes:
                scopes = [*scopes, "https://www.googleapis.com/auth/userinfo.email"]

        params = {
            "client_id": self._settings.google_oauth_client_id,
            "redirect_uri": self._settings.resolved_google_oauth_redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": _pkce_challenge(code_verifier),
            "code_challenge_method": "S256",
            "login_hint": acct.email_address,
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    async def complete_oauth_callback(
        self,
        *,
        code: str,
        state: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Validate state, exchange code + PKCE verifier, preserve refresh_token, and persist."""
        if not self._settings.google_oauth_client_id or not self._settings.google_oauth_client_secret:
            raise WorkspaceAuthError("Google OAuth client settings are missing")

        async with self._uow_factory() as uow:
            state_row = await uow.oauth_states.consume_state(state)
            if state_row is None:
                raise WorkspaceAuthError("Invalid or expired OAuth state token")
            account_id = int(state_row["workspace_account_id"])
            code_verifier = str(state_row["code_verifier"])
            actor_id = str(state_row["created_by"])

            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            expected_email = acct.email_address.strip().lower()
            existing_creds = self._vault.decrypt_json(acct.encrypted_creds)

        client = self._external_http or httpx.AsyncClient(timeout=20.0)
        close_after = self._external_http is None
        try:
            token_resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self._settings.google_oauth_client_id,
                    "client_secret": self._settings.google_oauth_client_secret.get_secret_value(),
                    "redirect_uri": self._settings.resolved_google_oauth_redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": code_verifier,
                },
            )
            if token_resp.status_code >= 400:
                raise WorkspaceAuthError(
                    f"OAuth token exchange failed ({token_resp.status_code}): {token_resp.text[:300]}"
                )
            token_data = token_resp.json()

            # Verify connected Google email matches slot
            access_token = token_data["access_token"]
            ui_resp = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if ui_resp.status_code >= 400:
                raise WorkspaceAuthError("Failed to verify Google userinfo email address")
            authed_email = str(ui_resp.json().get("email", "")).strip().lower()
        finally:
            if close_after:
                await client.aclose()

        if authed_email != expected_email:
            raise WorkspaceAuthError(
                f"Authenticated Google account '{authed_email}' does not match expected '{expected_email}'"
            )

        # Preserve prior refresh_token if Google omits it on re-consent
        refresh_token = token_data.get("refresh_token") or existing_creds.get("refresh_token")
        if not refresh_token:
            raise WorkspaceAuthError(
                "Google did not return a refresh_token and no prior refresh_token exists"
            )

        expires_in = int(token_data.get("expires_in", 3600))
        expiry = utcnow() + timedelta(seconds=expires_in)
        granted_scopes = (
            str(token_data.get("scope", "")).split()
            if token_data.get("scope")
            else json.loads(acct.scopes_json)
        )
        new_creds = {
            "client_id": self._settings.google_oauth_client_id,
            "client_secret": self._settings.google_oauth_client_secret.get_secret_value(),
            "access_token": access_token,
            "refresh_token": refresh_token,
        }
        encrypted = self._vault.encrypt_json(new_creds)

        async with self._uow_factory() as uow:
            updated = await uow.workspaces.update_fields(
                account_id,
                encrypted_creds=encrypted,
                token_expires_at=expiry,
                scopes_json=json.dumps(granted_scopes),
                status=AccountStatus.ACTIVE.value,
            )
            assert updated is not None
            serialized = self._serialize_account(updated)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="workspace.oauth_connected",
                entity_type="workspace_account",
                entity_id=account_id,
                after={"email": authed_email, "scopes": granted_scopes},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "workspace.updated", "payload": serialized})

        return serialized

    async def test_connection(self, account_id: int) -> dict[str, Any]:
        profile = await self._api.get_profile(account_id)
        return {
            "ok": True,
            "email_address": profile.get("emailAddress"),
            "history_id": profile.get("historyId"),
        }

    async def update_account_settings(
        self,
        account_id: int,
        *,
        warmup_phase: WarmupPhase | None = None,
        daily_cap: int | None = None,
        status: AccountStatus | None = None,
        account_role: AccountRole | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if warmup_phase is not None:
            updates["warmup_phase"] = warmup_phase.value
            if daily_cap is None:
                updates["daily_cap"] = WARMUP_CAPS[warmup_phase]
        if daily_cap is not None:
            updates["daily_cap"] = daily_cap
        if status is not None:
            updates["status"] = status.value
        if account_role is not None:
            updates["account_role"] = account_role.value

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            before = self._serialize_account(acct)
            updated = await uow.workspaces.update_fields(account_id, **updates)
            assert updated is not None
            after = self._serialize_account(updated)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace.updated",
                entity_type="workspace_account",
                entity_id=account_id,
                before=before,
                after=after,
            )
        return after

    async def delete_account(
        self,
        account_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Remove a registered Google Workspace account while preserving historical email/unsubscribe audit rows."""
        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{account_id} not found")
            if await uow.jobs.has_running_send_job_for_account(account_id):
                raise ConflictError(
                    f"Workspace account #{account_id} has an active in-flight send job; try again shortly"
                )
            before = self._serialize_account(acct)

            affected_drafts = await uow.jobs.cancel_queued_send_jobs_for_account(account_id)
            for did in affected_drafts:
                await uow.drafts.transition_status(
                    did,
                    expected_status=DraftStatus.QUEUED_SEND.value,
                    new_status=DraftStatus.APPROVED.value,
                )

            await uow.oauth_states.delete_for_account(account_id)
            await uow.outreach.detach_workspace_account(account_id)
            await uow.replies.detach_workspace_account(account_id)
            await uow.workspaces.delete_account(account_id)

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="workspace.removed",
                entity_type="workspace_account",
                entity_id=account_id,
                before=before,
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {
                    "type": "workspace.removed",
                    "payload": {"id": account_id, "label": before["label"]},
                },
            )
        return {
            "deleted": True,
            "id": account_id,
            "label": before["label"],
            "email_address": before["email_address"],
        }
