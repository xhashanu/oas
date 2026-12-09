"""Sellbird-style email verification orchestration, 30-day cache, credit cap, and auto-suppression."""

from __future__ import annotations

import hashlib
from typing import Any

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import AsyncUnitOfWork, UoWFactory
from oas.domain.enums import (
    EmailVerificationStatus,
    ProspectStatus,
    SuppressionEntryType,
    SuppressionReason,
)
from oas.domain.errors import NotFoundError, TransientVerificationError
from oas.infra.email_verifier import (
    EmailVerifier,
    VerificationResult,
    compute_deliverability_score,
    infer_email_pattern,
    normalize_email,
)
from oas.infra.search_providers import current_pacific_date_str
from oas.observability import get_logger

logger = get_logger(__name__)


def _verify_cache_key(email: str) -> str:
    digest = hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()
    return f"email_verify:{digest}"


class EmailVerificationService:
    """Coordinate 4-tier verification waterfall, domain pattern learning, and invalid suppression."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        verifier: EmailVerifier,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._verifier = verifier

    async def verify_email(
        self,
        email: str,
        *,
        force: bool = False,
        contact_source: str | None = None,
        contact_confidence: float | None = None,
        contact_name: str | None = None,
        pattern_confidence: float | None = None,
    ) -> VerificationResult:
        """Run 4-tier verification with intrinsic-only 30-day cache, credit gate, and dynamic scoring."""
        norm = normalize_email(email)
        cache_key = _verify_cache_key(norm)

        # Tier 0: Local hygiene runs before cache/quota (free, instant)
        hygiene = self._verifier.check_local_hygiene(norm)
        if hygiene is not None:
            await self._suppress_invalid_email(norm, detail=hygiene.detail)
            return hygiene.model_copy(update={"deliverability_score": 0.0})

        domain = norm.split("@", 1)[1]

        # Check suppression list domain chain & intrinsic-only cache
        async with self._uow_factory() as uow:
            sup_matches = await uow.suppression.find_matching_values(norm)
            domain_intel = await uow.domain_intel.get_by_domain(domain)
            cached = None if force else await uow.api_cache.get(cache_key)

        effective_pattern_conf = (
            pattern_confidence
            if pattern_confidence is not None
            else (float(domain_intel["pattern_confidence"]) if domain_intel else 0.0)
        )

        if sup_matches:
            return VerificationResult(
                email=norm,
                status=EmailVerificationStatus.INVALID,
                provider="suppression_list",
                deliverability_score=0.0,
                detail=f"suppressed:{sorted(sup_matches)[0]}",
                checked_at=utcnow(),
            )

        if isinstance(cached, dict):
            cached_status = EmailVerificationStatus(str(cached["status"]))
            cached_mx = cached.get("mx_provider")
            cached_catch_all = cached.get("is_catch_all")
            if cached_catch_all is None and domain_intel is not None:
                cached_catch_all = domain_intel.get("is_catch_all")
            dyn_score = compute_deliverability_score(
                norm,
                status=cached_status,
                contact_source=contact_source,
                contact_confidence=contact_confidence,
                contact_name=contact_name,
                mx_provider=str(cached_mx) if cached_mx else None,
                is_catch_all=cached_catch_all,
                pattern_confidence=effective_pattern_conf,
            )
            return VerificationResult(
                email=norm,
                status=cached_status,
                provider=str(cached.get("provider") or "cache"),
                mx_provider=cached_mx,
                is_catch_all=cached_catch_all,
                deliverability_score=dyn_score,
                detail=str(cached.get("detail") or "cached"),
                checked_at=utcnow(),
                cached=True,
            )

        # Tier 1: Keyless MX + provider detection + optional SMTP control probe
        mx_result, _mx_hosts, mx_provider = await self._verifier.check_mx_and_probe(norm)
        async with self._uow_factory() as uow:
            updated_intel = await uow.domain_intel.upsert_intel(
                domain,
                mx_provider=mx_provider,
                is_catch_all=mx_result.is_catch_all if mx_result else None,
            )
        if mx_result is not None:
            mx_score = compute_deliverability_score(
                norm,
                status=mx_result.status,
                contact_source=contact_source,
                contact_confidence=contact_confidence,
                contact_name=contact_name,
                mx_provider=mx_result.mx_provider or mx_provider,
                is_catch_all=mx_result.is_catch_all,
                pattern_confidence=effective_pattern_conf,
            )
            mx_result = mx_result.model_copy(update={"deliverability_score": mx_score})
            await self._cache_and_apply_side_effects(cache_key, mx_result)
            return mx_result

        known_catch_all = (
            updated_intel.get("is_catch_all")
            if isinstance(updated_intel, dict)
            else (domain_intel.get("is_catch_all") if domain_intel else None)
        )
        pre_score = compute_deliverability_score(
            norm,
            status=EmailVerificationStatus.GUESS,
            contact_source=contact_source,
            contact_confidence=contact_confidence,
            contact_name=contact_name,
            mx_provider=mx_provider,
            is_catch_all=known_catch_all,
            pattern_confidence=effective_pattern_conf,
        )

        # Tier 2: Pluggable external verifiers (only when Tier 0 & Tier 1 pass AND pre_score passes gate)
        result: VerificationResult | None = None
        if self._verifier.configured_api_providers:
            if not force and pre_score < self._settings.verify_api_min_pre_score:
                return VerificationResult(
                    email=norm,
                    status=EmailVerificationStatus.GUESS,
                    provider="keyless_mx",
                    mx_provider=mx_provider,
                    is_catch_all=known_catch_all,
                    deliverability_score=pre_score,
                    detail=f"skipped_low_pre_score:{pre_score:.2f}",
                    checked_at=utcnow(),
                )
            day_str = current_pacific_date_str()
            async with self._uow_factory() as uow:
                allowed, used = await uow.config.consume_daily_quota(
                    "email_verify_api",
                    day_str,
                    limit=self._settings.verify_api_daily_limit,
                )
            if not allowed:
                logger.warning(
                    "email_verify_api_daily_limit_reached",
                    used=used,
                    limit=self._settings.verify_api_daily_limit,
                )
                return VerificationResult(
                    email=norm,
                    status=EmailVerificationStatus.GUESS,
                    provider="keyless_mx",
                    mx_provider=mx_provider,
                    is_catch_all=known_catch_all,
                    deliverability_score=pre_score,
                    detail=f"daily_api_quota_reached:{used}/{self._settings.verify_api_daily_limit}",
                    checked_at=utcnow(),
                )
            try:
                result = await self._verifier.verify_external_api(norm, mx_provider=mx_provider)
            except TransientVerificationError:
                # Do not cache transient outages or mark invalid
                raise

        if result is None:
            result = VerificationResult(
                email=norm,
                status=EmailVerificationStatus.GUESS,
                provider="keyless_mx",
                mx_provider=mx_provider,
                is_catch_all=known_catch_all,
                deliverability_score=pre_score,
                detail="mx_valid_no_api_verifier_configured",
                checked_at=utcnow(),
            )
        else:
            final_score = compute_deliverability_score(
                norm,
                status=result.status,
                contact_source=contact_source,
                contact_confidence=contact_confidence,
                contact_name=contact_name,
                mx_provider=result.mx_provider or mx_provider,
                is_catch_all=result.is_catch_all,
                pattern_confidence=effective_pattern_conf,
            )
            result = result.model_copy(update={"deliverability_score": final_score})

        async with self._uow_factory() as uow:
            if result.is_catch_all is not None:
                await uow.domain_intel.upsert_intel(
                    domain,
                    mx_provider=result.mx_provider or mx_provider,
                    is_catch_all=result.is_catch_all,
                )
        await self._cache_and_apply_side_effects(cache_key, result)
        return result

    async def _suppress_invalid_email(self, email: str, *, detail: str) -> None:
        async with self._uow_factory() as uow:
            await uow.suppression.upsert_entry(
                entry_type=SuppressionEntryType.EMAIL.value,
                value=email,
                reason=SuppressionReason.INVALID_VERIFICATION.value,
                source_ref=f"verify:{detail[:180]}",
            )

    async def _cache_and_apply_side_effects(
        self, cache_key: str, result: VerificationResult
    ) -> None:
        if result.status == EmailVerificationStatus.INVALID:
            await self._suppress_invalid_email(result.email, detail=result.detail)

        # Cache verified, risky, and invalid outcomes (avoid long-caching unverified guesses when APIs are off?
        # Still cache invalid/verified/risky for verify_cache_ttl_days; guesses only if no API configured)
        if result.status in {
            EmailVerificationStatus.VERIFIED,
            EmailVerificationStatus.RISKY,
            EmailVerificationStatus.INVALID,
        }:
            ttl_seconds = self._settings.verify_cache_ttl_days * 86400
            async with self._uow_factory() as uow:
                await uow.api_cache.set(
                    cache_key,
                    namespace="email_verify",
                    payload={
                        "status": result.status.value,
                        "provider": result.provider,
                        "mx_provider": result.mx_provider,
                        "is_catch_all": result.is_catch_all,
                        "detail": result.detail,
                        "checked_at": result.checked_at.isoformat(),
                    },
                    ttl_seconds=ttl_seconds,
                )

    async def record_known_contact_pattern(
        self,
        *,
        domain: str,
        full_name: str | None,
        email: str,
        confidence: float = 0.85,
    ) -> str | None:
        """Learn and persist a domain's naming convention from a known valid contact."""
        pattern = infer_email_pattern(full_name, email)
        if pattern is None:
            return None
        async with self._uow_factory() as uow:
            await uow.domain_intel.upsert_intel(
                domain,
                learned_pattern=pattern,
                pattern_confidence=confidence,
            )
        return pattern

    async def _apply_result_to_prospect(
        self,
        uow: AsyncUnitOfWork,
        prospect: dict[str, Any],
        result: VerificationResult,
    ) -> dict[str, Any]:
        pid = int(prospect["id"])
        updates: dict[str, Any] = {
            "mx_valid": result.mx_provider not in {None, "none"},
            "email_verification_status": result.status.value,
            "email_verification_provider": result.provider,
            "email_verified_at": result.checked_at,
            "email_is_catch_all": result.is_catch_all,
            "email_mx_provider": result.mx_provider,
            "email_verification_detail": result.detail[:1000],
            "deliverability_score": float(result.deliverability_score),
        }
        if result.status == EmailVerificationStatus.INVALID:
            updates["status"] = ProspectStatus.SUPPRESSED.value
            cancelled = await uow.drafts.cancel_for_prospect(pid)
            await uow.jobs.cancel_queued_send_jobs_for_drafts(cancelled)
        elif (
            result.status == EmailVerificationStatus.VERIFIED
            and prospect.get("status") == ProspectStatus.NEEDS_REVIEW.value
            and prospect.get("suggested_tool_url")
        ):
            updates["status"] = ProspectStatus.QUALIFIED.value

        updated = await uow.prospects.update_fields(pid, **updates)
        assert updated is not None
        if result.status == EmailVerificationStatus.VERIFIED and prospect.get("contact_name"):
            pattern = infer_email_pattern(str(prospect["contact_name"]), result.email)
            if pattern:
                await uow.domain_intel.upsert_intel(
                    str(prospect["domain"]),
                    learned_pattern=pattern,
                    pattern_confidence=0.95,
                )
        return updated

    async def verify_prospect(
        self,
        prospect_id: int,
        *,
        force: bool = False,
        actor_id: str = "system",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "prospect-verify",
    ) -> dict[str, Any]:
        """Verify a prospect's contact_email, persist status/provider metadata, and auto-suppress invalid."""
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
            if prospect is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")

        email = prospect.get("contact_email")
        if not email:
            return {
                "prospect": prospect,
                "result": None,
                "skipped": True,
                "reason": "missing_contact_email",
            }

        result = await self.verify_email(
            str(email),
            force=force,
            contact_source=str(prospect.get("contact_source") or "unknown"),
            contact_confidence=float(prospect.get("contact_confidence") or 0.0),
            contact_name=str(prospect["contact_name"]) if prospect.get("contact_name") else None,
        )
        async with self._uow_factory() as uow:
            updated = await self._apply_result_to_prospect(uow, prospect, result)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.verified",
                entity_type="prospect",
                entity_id=prospect_id,
                before={
                    "email_verification_status": prospect.get("email_verification_status"),
                    "status": prospect.get("status"),
                },
                after={
                    "email_verification_status": updated.get("email_verification_status"),
                    "provider": result.provider,
                    "status": updated.get("status"),
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "prospect.verified", "payload": updated},
            )
        return {"prospect": updated, "result": result.model_dump(mode="json"), "skipped": False}

    async def verify_batch(
        self,
        *,
        prospect_ids: list[int] | None = None,
        limit: int = 50,
        force: bool = False,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "verify-batch",
    ) -> dict[str, Any]:
        """Verify multiple prospects in batch and summarize 4-state counts."""
        async with self._uow_factory() as uow:
            if prospect_ids:
                targets = await uow.prospects.get_by_ids(prospect_ids[:limit])
            else:
                targets = await uow.prospects.list_unverified_candidates(limit=limit)

        summary = {"verified": 0, "risky": 0, "guess": 0, "invalid": 0, "skipped": 0, "errors": 0}
        processed: list[dict[str, Any]] = []

        for target in targets:
            pid = int(target["id"])
            try:
                res = await self.verify_prospect(
                    pid,
                    force=force,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
            except TransientVerificationError as exc:
                logger.warning("verify_batch_transient_error", prospect_id=pid, error=str(exc))
                summary["errors"] += 1
                continue
            if res.get("skipped"):
                summary["skipped"] += 1
                continue
            verif_status = str(res["prospect"]["email_verification_status"])
            summary[verif_status] = summary.get(verif_status, 0) + 1
            processed.append(
                {
                    "prospect_id": pid,
                    "email": res["prospect"].get("contact_email"),
                    "verification_status": verif_status,
                    "provider": res["prospect"].get("email_verification_provider"),
                }
            )

        return {"total_targeted": len(targets), "summary": summary, "results": processed}

    async def get_verifier_status(self) -> dict[str, Any]:
        """Return active verification providers, daily API quota usage, and prospect breakdown."""
        day_str = current_pacific_date_str()
        async with self._uow_factory() as uow:
            used_today = await uow.config.get_counter(f"email_verify_api_quota:{day_str}")
            counts = await uow.prospects.get_verification_counts()

        api_providers = self._verifier.configured_api_providers
        return {
            "keyless_mx": True,
            "smtp_control_probe": self._settings.verify_smtp_control_probe,
            "api_providers": api_providers,
            "has_external_api": len(api_providers) > 0,
            "daily_quota": {
                "date_pt": day_str,
                "used": used_today,
                "limit": self._settings.verify_api_daily_limit,
                "remaining": max(0, self._settings.verify_api_daily_limit - used_today),
            },
            "cache_ttl_days": self._settings.verify_cache_ttl_days,
            "prospect_counts": counts,
        }
