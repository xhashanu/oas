"""Unified, token-efficient LLM gateway with static-first prompt caching and daily budget caps."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.infra.telegram_client import TelegramHttpClient
from oas.observability import get_logger

logger = get_logger(__name__)

# Approximate blended $/1M token rates for budget circuit-breaking
_MODEL_RATES_PER_M: dict[str, tuple[float, float]] = {
    "bu-ultrafast": (0.24, 1.20),
    "bu-fast": (0.12, 0.60),
    "gemini-2.5-flash-lite": (0.075, 0.30),
    "gemini-2.5-flash": (0.15, 0.60),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-sonnet-4": (3.00, 15.00),
}

_ROLE_MAX_OUTPUT_TOKENS: dict[str, int] = {
    "quill": 350,
    "pulse": 200,
    "atlas": 500,
    "meeting": 180,
    "scout": 300,
    "sage": 450,
    "nova": 500,
    "forge": 450,
    "sentinel": 200,
}


def estimate_cost_usd(
    model: str,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
) -> float:
    low = model.lower()
    in_rate, out_rate = (0.15, 0.60)
    for prefix, rates in _MODEL_RATES_PER_M.items():
        if prefix in low:
            in_rate, out_rate = rates
            break
    uncached_in = max(0, input_tokens - cached_tokens)
    cached_cost = (cached_tokens / 1_000_000.0) * (in_rate * 0.25)
    uncached_cost = (uncached_in / 1_000_000.0) * in_rate
    out_cost = (output_tokens / 1_000_000.0) * out_rate
    return round(cached_cost + uncached_cost + out_cost, 6)


@dataclass(frozen=True)
class BudgetCheckResult:
    allowed: bool
    reason: str | None
    daily_tokens_used: int
    daily_token_budget: int
    daily_cost_usd: float
    daily_usd_cap: float
    agent_tokens_used: int
    agent_token_cap: int


@dataclass(frozen=True)
class LlmCompletionResult:
    ok: bool
    text: str
    parsed_json: dict[str, Any] | None
    model: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    est_cost_usd: float
    fallback_reason: str | None = None


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return None
        try:
            loaded = json.loads(m.group(0))
            return loaded if isinstance(loaded, dict) else None
        except ValueError:
            return None


class LlmGateway:
    """Centralized LLM client enforcing prompt caching layout, tiered routing, and hard daily caps."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        telegram: TelegramHttpClient | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._telegram = telegram
        self._alerted_80_day: str | None = None
        self._alerted_100_day: str | None = None

    @property
    def configured(self) -> bool:
        if self._settings.llm_api_key is not None and self._settings.llm_api_key.get_secret_value().strip():
            return True
        base = (self._settings.llm_base_url or "").lower()
        return "11434" in base or "ollama" in base

    def resolve_model_for_agent(
        self,
        agent_slug: str,
        *,
        model_override: str | None = None,
    ) -> str:
        if model_override and model_override.strip():
            return model_override.strip()
        base_model = (self._settings.llm_model or "gpt-4o-mini").strip()
        fast_model = (self._settings.llm_fast_model or "").strip()
        slug = agent_slug.strip().lower()
        if slug in {"quill", "pulse", "scout"}:
            if fast_model:
                return fast_model
            if "gemini-2.5-flash" in base_model and "lite" not in base_model:
                return "gemini-2.5-flash-lite"
        return base_model

    async def check_budget(self, agent_slug: str) -> BudgetCheckResult:
        async with self._uow_factory() as uow:
            global_sum = await uow.agents.get_daily_usage_summary()
            agent_sum = await uow.agents.get_daily_usage_summary(agent_slug=agent_slug)
            profile = await uow.agents.get_profile(agent_slug)

        daily_tokens = int(global_sum["total_tokens"])
        daily_usd = float(global_sum["est_cost_usd"])
        agent_tokens = int(agent_sum["total_tokens"])
        agent_cap = int(profile["daily_token_cap"]) if profile else 100_000

        token_budget = int(self._settings.llm_daily_token_budget)
        usd_cap = float(self._settings.llm_daily_usd_cap)

        reason: str | None = None
        if daily_tokens >= token_budget:
            reason = f"daily_token_budget_exceeded ({daily_tokens}/{token_budget})"
        elif daily_usd >= usd_cap:
            reason = f"daily_usd_cap_exceeded (${daily_usd:.3f}/${usd_cap:.2f})"
        elif agent_tokens >= agent_cap:
            reason = f"agent_token_cap_exceeded ({agent_tokens}/{agent_cap})"

        await self._maybe_alert_budget(
            daily_tokens=daily_tokens,
            token_budget=token_budget,
            daily_usd=daily_usd,
            usd_cap=usd_cap,
        )

        return BudgetCheckResult(
            allowed=reason is None,
            reason=reason,
            daily_tokens_used=daily_tokens,
            daily_token_budget=token_budget,
            daily_cost_usd=daily_usd,
            daily_usd_cap=usd_cap,
            agent_tokens_used=agent_tokens,
            agent_token_cap=agent_cap,
        )

    async def _maybe_alert_budget(
        self,
        *,
        daily_tokens: int,
        token_budget: int,
        daily_usd: float,
        usd_cap: float,
    ) -> None:
        if self._telegram is None or not self._settings.telegram_admin_chat_ids:
            return
        from oas.db.models import utcnow

        day_key = utcnow().strftime("%Y-%m-%d")
        ratio = max(
            daily_tokens / max(1, token_budget),
            daily_usd / max(0.01, usd_cap),
        )
        msg: str | None = None
        if ratio >= 1.0 and self._alerted_100_day != day_key:
            self._alerted_100_day = day_key
            msg = (
                f"[OAS Budget 100%] Daily LLM cap reached: {daily_tokens:,}/{token_budget:,} tokens "
                f"(${daily_usd:.3f}/${usd_cap:.2f}). Non-critical agents switched to deterministic fallback."
            )
        elif ratio >= 0.80 and self._alerted_80_day != day_key:
            self._alerted_80_day = day_key
            msg = (
                f"[OAS Budget 80%] Daily LLM usage at {int(ratio * 100)}%: "
                f"{daily_tokens:,}/{token_budget:,} tokens (${daily_usd:.3f}/${usd_cap:.2f})."
            )
        if msg:
            try:
                await self._telegram.send_alert(
                    title="OAS LLM Daily Budget Alert",
                    details=msg,
                    severity="critical" if ratio >= 1.0 else "warning",
                )
            except Exception:
                pass

    async def record_external_usage(
        self,
        *,
        agent_slug: str,
        model: str,
        input_tokens: int,
        cached_tokens: int = 0,
        output_tokens: int = 0,
        est_cost_usd: float | None = None,
        task_id: int | None = None,
    ) -> None:
        cost = (
            float(est_cost_usd)
            if est_cost_usd is not None and est_cost_usd > 0
            else estimate_cost_usd(
                model,
                input_tokens=input_tokens,
                cached_tokens=cached_tokens,
                output_tokens=output_tokens,
            )
        )
        async with self._uow_factory() as uow:
            await uow.agents.record_llm_usage(
                agent_slug=agent_slug,
                model=model,
                input_tokens=input_tokens,
                cached_tokens=cached_tokens,
                output_tokens=output_tokens,
                est_cost_usd=cost,
                task_id=task_id,
            )
            await uow.commit()

    async def complete(
        self,
        *,
        agent_slug: str,
        static_system_prompt: str,
        dynamic_user_prompt: str,
        role_cap_key: str | None = None,
        max_output_tokens: int | None = None,
        model_override: str | None = None,
        expect_json: bool = False,
        task_id: int | None = None,
        temperature: float = 0.2,
    ) -> LlmCompletionResult:
        """
        Execute an LLM call with Static-First -> Dynamic-Last prompt ordering
        to maximize implicit prefix caching, strictly enforcing daily budgets.
        """
        model = self.resolve_model_for_agent(agent_slug, model_override=model_override)
        if not self.configured:
            return LlmCompletionResult(
                ok=False,
                text="",
                parsed_json=None,
                model=model,
                input_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                est_cost_usd=0.0,
                fallback_reason="llm_unconfigured",
            )

        budget = await self.check_budget(agent_slug)
        if not budget.allowed:
            logger.warning("llm_budget_blocked", agent_slug=agent_slug, reason=budget.reason)
            return LlmCompletionResult(
                ok=False,
                text="",
                parsed_json=None,
                model=model,
                input_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                est_cost_usd=0.0,
                fallback_reason=budget.reason,
            )

        cap_key = (role_cap_key or agent_slug).strip().lower()
        eff_max_out = max_output_tokens or _ROLE_MAX_OUTPUT_TOKENS.get(cap_key, 350)

        api_key = (
            self._settings.llm_api_key.get_secret_value().strip()
            if self._settings.llm_api_key is not None
            else ""
        )
        base_url = (self._settings.llm_base_url or "https://api.openai.com/v1").rstrip("/")
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": static_system_prompt},
                {"role": "user", "content": dynamic_user_prompt},
            ],
            "max_tokens": eff_max_out,
            "temperature": temperature,
        }
        if expect_json and "openai" in base_url:
            payload["response_format"] = {"type": "json_object"}

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.warning("llm_gateway_call_failed", agent_slug=agent_slug, error=str(exc))
            return LlmCompletionResult(
                ok=False,
                text="",
                parsed_json=None,
                model=model,
                input_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                est_cost_usd=0.0,
                fallback_reason=f"llm_http_error: {str(exc)[:140]}",
            )

        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or "").strip()

        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        prompt_details = usage.get("prompt_tokens_details") or {}
        cached_tok = int(prompt_details.get("cached_tokens") or 0)
        cost = estimate_cost_usd(
            model,
            input_tokens=in_tok,
            cached_tokens=cached_tok,
            output_tokens=out_tok,
        )

        await self.record_external_usage(
            agent_slug=agent_slug,
            model=model,
            input_tokens=in_tok,
            cached_tokens=cached_tok,
            output_tokens=out_tok,
            est_cost_usd=cost,
            task_id=task_id,
        )

        parsed = _extract_json_block(content) if expect_json else None
        return LlmCompletionResult(
            ok=bool(content),
            text=content,
            parsed_json=parsed,
            model=model,
            input_tokens=in_tok,
            cached_tokens=cached_tok,
            output_tokens=out_tok,
            est_cost_usd=cost,
        )
