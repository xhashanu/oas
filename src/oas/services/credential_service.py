"""Saved Profiles & Portal Credentials Vault service with MultiFernet encryption & Lychee checks."""

from __future__ import annotations

from typing import Any

from bs4 import BeautifulSoup

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    CredentialAuthMethod,
    CredentialVerificationStatus,
    LinkStatus,
    TargetDomainSiteType,
)
from oas.domain.errors import NotFoundError, PolicyDeniedError, SSRFBlockedError, ValidationError
from oas.domain.urls import canonical_domain, clean_url
from oas.infra.http_safe import SafeHttpClient, resolve_and_validate_host, validate_http_url
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.vault import VaultCrypto
from oas.services.domain_prospect_service import ensure_target_domain_in_uow


class CredentialService:
    """Manage portal_credentials CRUD, auto-capture, audited reveal, and link verification."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        vault: VaultCrypto,
        http_client: SafeHttpClient | None = None,
        lychee: LycheeAdapter | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._vault = vault
        self._http = http_client
        self._lychee = lychee

    def _encrypt_secret(self, raw: str | None) -> bytes | None:
        if raw is None or not raw:
            return None
        return self._vault.encrypt_json({"value": raw})

    def _decrypt_secret(self, blob: bytes | None) -> str | None:
        if not blob:
            return None
        data = self._vault.decrypt_json(blob)
        val = data.get("value")
        return str(val) if val is not None else None

    @staticmethod
    async def _validate_optional_url(raw_url: str | None) -> str | None:
        if raw_url is None or not raw_url.strip():
            return None
        norm, host, port = validate_http_url(raw_url.strip())
        await resolve_and_validate_host(host, port)
        return clean_url(norm)

    async def list_credentials(
        self,
        *,
        verification_status: str | None = None,
        target_domain_id: int | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            items, total = await uow.portal_credentials.list_filtered(
                verification_status=verification_status,
                target_domain_id=target_domain_id,
                domain=domain,
                search=search,
                limit=limit,
                offset=offset,
            )
            summary = await uow.portal_credentials.get_summary_counts()
        return {
            "credentials": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "summary": summary,
        }

    async def get_credential(self, cred_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            row = await uow.portal_credentials.get_by_id(cred_id)
        if row is None:
            raise NotFoundError(f"PortalCredential #{cred_id} not found")
        return row

    async def create_credential(
        self,
        *,
        platform_name: str,
        portal_url: str,
        login_email: str,
        domain: str | None = None,
        login_url: str | None = None,
        profile_url: str | None = None,
        auth_method: str = CredentialAuthMethod.EMAIL_OTP.value,
        username: str | None = None,
        password: str | None = None,
        recovery_notes: str | None = None,
        notes: str | None = None,
        backlink_action_id: int | None = None,
        workspace_account_id: int | None = None,
        extra_meta: dict[str, Any] | None = None,
        verification_status: str = CredentialVerificationStatus.UNVERIFIED.value,
        login_verified: bool = False,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        safe_portal = await self._validate_optional_url(portal_url)
        if not safe_portal:
            raise ValidationError("Valid portal_url is required")
        safe_login = await self._validate_optional_url(login_url)
        safe_profile = await self._validate_optional_url(profile_url)
        clean_dom = canonical_domain(domain or safe_portal)
        if not clean_dom:
            raise ValidationError("Valid domain is required")
        clean_email = login_email.strip().lower()
        if not clean_email or "@" not in clean_email:
            raise ValidationError("Valid login_email is required")
        if auth_method not in {m.value for m in CredentialAuthMethod}:
            raise ValidationError(f"Unsupported auth_method '{auth_method}'")

        pw_enc = self._encrypt_secret(password)
        rec_enc = self._encrypt_secret(recovery_notes)

        async with self._uow_factory() as uow:
            td = await ensure_target_domain_in_uow(
                uow,
                clean_dom,
                site_type=TargetDomainSiteType.DIRECTORY.value,
                display_name=platform_name.strip()[:255] if platform_name else None,
            )
            assert td is not None
            saved, created = await uow.portal_credentials.upsert_credential(
                target_domain_id=int(td["id"]),
                domain=clean_dom,
                platform_name=platform_name.strip() or clean_dom,
                portal_url=safe_portal,
                login_url=safe_login,
                profile_url=safe_profile,
                auth_method=auth_method,
                login_email=clean_email,
                username=username.strip() if username and username.strip() else None,
                password_enc=pw_enc,
                recovery_notes_enc=rec_enc,
                extra_meta=extra_meta,
                backlink_action_id=backlink_action_id,
                workspace_account_id=workspace_account_id,
                verification_status=verification_status,
                login_verified=login_verified,
                verified_by=actor_id if login_verified else None,
                notes=notes,
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="credential.created" if created else "credential.updated",
                entity_type="portal_credential",
                entity_id=saved["id"],
                after=saved,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "credential.updated", "payload": saved})
        return saved

    async def update_credential(
        self,
        cred_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        if "platform_name" in updates and updates["platform_name"]:
            fields["platform_name"] = str(updates["platform_name"]).strip()[:120]
        if "portal_url" in updates and updates["portal_url"]:
            fields["portal_url"] = await self._validate_optional_url(str(updates["portal_url"]))
        if "login_url" in updates:
            fields["login_url"] = await self._validate_optional_url(updates["login_url"])
        if "profile_url" in updates:
            fields["profile_url"] = await self._validate_optional_url(updates["profile_url"])
        if "auth_method" in updates and updates["auth_method"]:
            am = str(updates["auth_method"]).strip()
            if am not in {m.value for m in CredentialAuthMethod}:
                raise ValidationError(f"Unsupported auth_method '{am}'")
            fields["auth_method"] = am
        if "login_email" in updates and updates["login_email"]:
            clean_email = str(updates["login_email"]).strip().lower()
            if "@" not in clean_email:
                raise ValidationError("Valid login_email is required")
            fields["login_email"] = clean_email
        if "username" in updates:
            fields["username"] = str(updates["username"]).strip() if updates["username"] else None
        if "password" in updates:
            pw = updates["password"]
            fields["password_enc"] = self._encrypt_secret(str(pw)) if pw else None
        if "recovery_notes" in updates:
            rn = updates["recovery_notes"]
            fields["recovery_notes_enc"] = self._encrypt_secret(str(rn)) if rn else None
        if "verification_status" in updates and updates["verification_status"]:
            vs = str(updates["verification_status"]).strip()
            if vs not in {v.value for v in CredentialVerificationStatus}:
                raise ValidationError(f"Unsupported verification_status '{vs}'")
            fields["verification_status"] = vs
        if "notes" in updates:
            fields["notes"] = updates["notes"]

        async with self._uow_factory() as uow:
            before = await uow.portal_credentials.get_by_id(cred_id)
            if before is None:
                raise NotFoundError(f"PortalCredential #{cred_id} not found")
            after = (
                await uow.portal_credentials.update_fields(cred_id, **fields) if fields else before
            )
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="credential.updated",
                entity_type="portal_credential",
                entity_id=cred_id,
                before=before,
                after=after,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "credential.updated", "payload": after})
        return after

    async def delete_credential(
        self,
        cred_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> bool:
        async with self._uow_factory() as uow:
            before = await uow.portal_credentials.get_by_id(cred_id)
            if before is None:
                return False
            deleted = await uow.portal_credentials.delete_by_id(cred_id)
            if deleted:
                await uow.target_domains.recompute_link_counts(int(before["target_domain_id"]))
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="credential.deleted",
                    entity_type="portal_credential",
                    entity_id=cred_id,
                    before=before,
                )
        return deleted

    async def capture_from_backlink_action(
        self,
        *,
        action: dict[str, Any],
        login_email: str | None = None,
        username: str | None = None,
        password: str | None = None,
        auth_method: str | None = None,
        profile_url: str | None = None,
        workspace_account_id: int | None = None,
        platform_name: str | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Auto-capture signup/profile credential from browser-use execution or manual handoff."""
        dom = canonical_domain(str(action.get("target_domain") or action.get("target_url") or ""))
        if not dom:
            return None
        email_val = (login_email or self._settings.owner_email or "").strip().lower()
        if not email_val:
            return None

        payload = dict(action.get("payload") or {})
        eff_platform = (
            platform_name
            or str(payload.get("platform_name") or payload.get("directory_name") or dom)
        ).strip()[:120]
        eff_auth = auth_method or (
            CredentialAuthMethod.PASSWORD.value if password else CredentialAuthMethod.EMAIL_OTP.value
        )
        eff_profile = profile_url or (
            str(action["result_url"])
            if action.get("result_url") and str(action["result_url"]) != str(action.get("target_url"))
            else None
        )
        pw_enc = self._encrypt_secret(password)

        async with self._uow_factory() as uow:
            td = await ensure_target_domain_in_uow(
                uow,
                dom,
                funnel=str(action.get("funnel") or ""),
                display_name=eff_platform,
            )
            assert td is not None
            saved, _ = await uow.portal_credentials.upsert_credential(
                target_domain_id=int(td["id"]),
                backlink_action_id=int(action["id"]),
                workspace_account_id=workspace_account_id,
                domain=dom,
                platform_name=eff_platform,
                portal_url=str(action["target_url"]),
                login_url=str(action.get("last_paused_url") or action["target_url"]),
                profile_url=eff_profile,
                auth_method=eff_auth,
                login_email=email_val,
                username=username,
                password_enc=pw_enc,
                extra_meta=extra_meta or {"funnel": action.get("funnel"), "action_id": action.get("id")},
                verification_status=CredentialVerificationStatus.UNVERIFIED.value,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "credential.updated", "payload": saved})
        return saved

    async def reveal_credential(
        self,
        cred_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Strictly owner/dashboard-only reveal; blocks OAS_AGENT_KEY (403) and logs audit_log."""
        if ("agent:mcp" in actor_scopes and "admin:*" not in actor_scopes) or (
            "dashboard:write" not in actor_scopes and "admin:*" not in actor_scopes
        ):
            raise PolicyDeniedError(
                "CREDENTIAL_REVEAL_FORBIDDEN",
                "Agent keys and read-only callers cannot reveal vaulted credentials",
                status_code=403,
            )

        async with self._uow_factory() as uow:
            model = await uow.portal_credentials.get_model(cred_id)
            if model is None:
                raise NotFoundError(f"PortalCredential #{cred_id} not found")
            password = self._decrypt_secret(model.password_enc)
            recovery_notes = self._decrypt_secret(model.recovery_notes_enc)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="credential.revealed",
                entity_type="portal_credential",
                entity_id=cred_id,
                after={"domain": model.domain, "login_email": model.login_email},
            )
            return {
                "id": model.id,
                "domain": model.domain,
                "platform_name": model.platform_name,
                "login_email": model.login_email,
                "username": model.username or "",
                "password": password or "",
                "recovery_notes": recovery_notes or "",
                "login_url": model.login_url,
                "profile_url": model.profile_url,
            }

    async def verify_credential(
        self,
        cred_id: int,
        *,
        login_verified: bool | None = None,
        profile_url_verified: bool | None = None,
        backlink_verified: bool | None = None,
        verified_rel: str | None = None,
        notes: str | None = None,
        run_live_link_check: bool = False,
        actor_id: str = "dashboard:owner",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "cred-verify",
    ) -> dict[str, Any]:
        """Update manual verification ticks and optionally run SafeHttpClient + Lychee link check."""
        async with self._uow_factory() as uow:
            before = await uow.portal_credentials.get_by_id(cred_id)
        if before is None:
            raise NotFoundError(f"PortalCredential #{cred_id} not found")

        now = utcnow()
        new_login = bool(before["login_verified"]) if login_verified is None else bool(login_verified)
        new_profile = (
            bool(before["profile_url_verified"])
            if profile_url_verified is None
            else bool(profile_url_verified)
        )
        new_backlink = (
            bool(before["backlink_verified"])
            if backlink_verified is None
            else bool(backlink_verified)
        )
        new_rel = verified_rel if verified_rel is not None else before.get("verified_rel")
        live_check_result: dict[str, Any] | None = None

        if run_live_link_check:
            target_url = str(before.get("profile_url") or before.get("portal_url") or "").strip()
            if not target_url:
                raise ValidationError("Credential has no profile_url or portal_url to verify")
            if self._http is None or self._lychee is None:
                raise ValidationError("HTTP/Lychee verification adapter is not configured")

            http_ok = False
            found_url: str | None = None
            engine = "none"
            detail = ""
            rel_val = "missing"
            try:
                resp = await self._http.get(target_url)
                if resp.status_code == 200:
                    http_ok = True
                    res = await self._lychee.verify_domain_backlinks(
                        resp.text,
                        base_url=resp.url,
                        target_domain=self._settings.site_domain,
                    )
                    lychee_status = str(res["status"])
                    found_url = str(res["found_url"]) if res.get("found_url") else None
                    engine = str(res.get("engine") or "lychee")
                    detail = (
                        f"found={len(res.get('found_urls') or [])};"
                        f"broken={len(res.get('broken_target_urls') or [])}"
                    )
                    if lychee_status == LinkStatus.LIVE.value:
                        rel_val = "dofollow"
                    elif lychee_status == LinkStatus.NOFOLLOW.value:
                        rel_val = "nofollow"
                    else:
                        soup = BeautifulSoup(resp.text, "html.parser")
                        canon_tag = soup.find("link", rel=lambda v: v and "canonical" in str(v).lower())
                        canon_href = str(canon_tag.get("href") or "").strip() if canon_tag else ""
                        if canon_href and canonical_domain(canon_href) == canonical_domain(self._settings.site_domain):
                            rel_val = "canonical"
                            found_url = canon_href
                        else:
                            rel_val = LinkStatus.MISSING.value
                else:
                    detail = f"http_{resp.status_code}"
                    engine = "http_status"
            except SSRFBlockedError as exc:
                detail = f"ssrf_blocked:{str(exc)[:120]}"
                engine = "ssrf_blocked"
            except Exception as exc:
                detail = f"{type(exc).__name__}:{str(exc)[:120]}"
                engine = "network_error"

            new_profile = http_ok
            if rel_val in {"dofollow", "nofollow", "canonical"}:
                new_backlink = True
                new_rel = rel_val
                new_status = CredentialVerificationStatus.LIVE_VERIFIED.value
            else:
                new_backlink = False
                new_status = CredentialVerificationStatus.NEEDS_ATTENTION.value

            live_check_result = {
                "checked_url": target_url,
                "http_ok": http_ok,
                "rel": rel_val,
                "found_url": found_url,
                "engine": engine,
                "detail": detail,
            }
        else:
            if new_backlink and new_profile:
                new_status = CredentialVerificationStatus.LIVE_VERIFIED.value
            elif new_login or new_profile or new_backlink:
                new_status = CredentialVerificationStatus.MANUAL_VERIFIED.value
            else:
                new_status = CredentialVerificationStatus.UNVERIFIED.value

        async with self._uow_factory() as uow:
            updated = await uow.portal_credentials.update_fields(
                cred_id,
                login_verified=new_login,
                profile_url_verified=new_profile,
                backlink_verified=new_backlink,
                verified_rel=new_rel,
                verification_status=new_status,
                verified_by=actor_id,
                verified_at=now if new_status != CredentialVerificationStatus.UNVERIFIED.value else None,
                last_checked_at=now if run_live_link_check else before.get("last_checked_at"),
                notes=notes if notes is not None else before.get("notes"),
            )
            assert updated is not None
            await uow.target_domains.recompute_link_counts(int(before["target_domain_id"]))
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="credential.verified",
                entity_type="portal_credential",
                entity_id=cred_id,
                before={
                    "verification_status": before["verification_status"],
                    "login_verified": before["login_verified"],
                    "profile_url_verified": before["profile_url_verified"],
                    "backlink_verified": before["backlink_verified"],
                },
                after={
                    "verification_status": updated["verification_status"],
                    "verified_rel": updated.get("verified_rel"),
                    "live_check": live_check_result,
                },
            )
            await uow.outbox.emit("ws.broadcast", {"type": "credential.updated", "payload": updated})

        return {"credential": updated, "live_check": live_check_result}
