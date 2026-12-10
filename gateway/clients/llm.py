"""``bot.gateway.llm`` — the provider-neutral LLM client (PLAN §5.3, §5.4).

    resp = await bot.gateway.llm.complete(LLMRequest(
        role="turn", messages=[...], tools=[...],
        guild_id=guild.id, user_id=member.id,
        correlation_id=turn_id, feature="shades",
    ))
    verdict = await bot.gateway.llm.moderate(text, guild_id=guild.id,
                                             correlation_id=turn_id)
    state = await bot.gateway.llm.tier_state(guild.id)   # for /config, /dev

Per call: usage tier of the server (budget + global pressure, hysteresis) →
catalogue entry (provider, model, prices) → ``CallSpec`` through the single
``GatewayExecutor`` (quotas, provider rate limits, retries, circuit breaker,
logs) → exact cost in micro-dollars added to the server's and Moddy's daily
spend → ``LLMResponse``. When the role's provider is down (circuit open,
retries exhausted on timeouts / 5xx / 429) and the catalogue gives a fallback,
the call is replayed once on the fallback.

Safety roles (``moderation``, ``judge``) skip the tier lookup: they are never
degraded. Existing AI features keep ``AIClient`` (``gateway/clients/ai.py``).
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Awaitable, Callable, Optional

from ..errors import (
    APIUnavailableError,
    ConfigurationError,
    GatewayError,
    GatewayTimeoutError,
    ProviderError,
    RateLimitError,
)
from ..executor import GatewayExecutor
from ..llm.catalog import (
    MODERATION_ROLES,
    SAFETY_ROLES,
    TIERS,
    Catalog,
    CatalogEntry,
    CatalogStore,
    estimate_cost,
)
from ..llm.tiers import BudgetTracker, TierState, TIER_FULL
from ..llm.types import (
    LLMCallRecord,
    LLMRequest,
    LLMResponse,
    ModerationVerdict,
    ProviderReply,
    Usage,
)
from ..ratelimit import UNIT_REQUESTS
from ..spec import CallSpec, QuotaTarget

logger = logging.getLogger("moddy.gateway.llm")

OP_COMPLETE = "llm_complete"
OP_MODERATE = "llm_moderate"
_DEFAULT_TIMEOUT = 30.0

PremiumResolver = Callable[[int], Awaitable[bool]]
TelemetryHook = Callable[[LLMCallRecord], None]


def _is_outage(exc: BaseException) -> bool:
    """Errors that mean "this provider is down right now" (worth the fallback)."""
    if isinstance(exc, (APIUnavailableError, GatewayTimeoutError, RateLimitError)):
        return True
    return isinstance(exc, ProviderError) and exc.status >= 500


class LLMClient:
    def __init__(
        self,
        executor: GatewayExecutor,
        catalog: CatalogStore,
        budget: BudgetTracker,
        *,
        has_provider: Callable[[str], bool],
        timeouts: Optional[dict[str, float]] = None,
        premium_resolver: Optional[PremiumResolver] = None,
        on_llm_call: Optional[TelemetryHook] = None,
    ):
        self._executor = executor
        self._catalog = catalog
        self._budget = budget
        self._has_provider = has_provider
        self._timeouts = dict(timeouts or {})
        self._premium_resolver = premium_resolver
        self.on_llm_call = on_llm_call

    # ------------------------------------------------------------ wiring

    def set_premium_resolver(self, resolver: Optional[PremiumResolver]) -> None:
        """``async (guild_id) -> bool``. Set by the bot (needs ``bot``)."""
        self._premium_resolver = resolver

    def set_telemetry_hook(self, hook: Optional[TelemetryHook]) -> None:
        self.on_llm_call = hook

    def set_redis(self, redis) -> None:
        self._catalog.set_redis(redis)
        self._budget.set_redis(redis)

    # ------------------------------------------------------------ reads

    async def catalog(self) -> Catalog:
        return await self._catalog.get()

    async def tier_state(self, guild_id: Optional[int]) -> TierState:
        """Current usage tier of a server (shown in /config and /dev shades inspect)."""
        premium = await self._is_premium(guild_id)
        return await self._budget.current(guild_id, premium=premium)

    async def force_tier(self, guild_id: int, tier: Optional[int], ttl_seconds: int) -> bool:
        """Team override of a server's tier (``/dev shades tier``); ``None`` clears it."""
        return await self._budget.force(guild_id, tier, ttl_seconds)

    async def forced_tier_ttl(self, guild_id: int) -> Optional[int]:
        return await self._budget.forced_ttl(guild_id)

    async def _is_premium(self, guild_id: Optional[int]) -> bool:
        if guild_id is None or self._premium_resolver is None:
            return False
        try:
            return bool(await self._premium_resolver(guild_id))
        except Exception as exc:
            logger.warning("Premium lookup failed for guild %s (treated as free): %s",
                           guild_id, exc)
            return False

    async def _resolve_tier(self, role: str, guild_id: Optional[int],
                            override: Optional[int]) -> int:
        if role in SAFETY_ROLES:
            return TIER_FULL  # same model at every tier, never degraded
        if override is not None:
            return min(max(int(override), TIERS[0]), TIERS[-1])
        return (await self.tier_state(guild_id)).tier

    # ------------------------------------------------------------ calls

    def _spec(self, *, entry: CatalogEntry, operation: str, payload: dict, role: str,
              tier: int, version: str, guild_id: Optional[int], user_id: Optional[int],
              correlation_id: str, feature: Optional[str]) -> CallSpec:
        quota_type = f"llm_{role}"
        quota = ([QuotaTarget.guild(guild_id, quota_type)] if guild_id is not None
                 else [QuotaTarget.global_(quota_type)])
        return CallSpec(
            provider=entry.provider,
            operation=operation,
            model=entry.model,
            payload=payload,
            quota=quota,
            call_type=quota_type,
            correlation_id=correlation_id,
            metadata={
                "guild_id": guild_id,
                "user_id": user_id,
                "llm_role": role,
                "feature": feature,
                "tier": tier,
                "catalog_version": version,
                "pricing": {
                    "in": entry.price_in_micros,
                    "out": entry.price_out_micros,
                    "cached_in": entry.price_cached_in_micros,
                },
            },
            rate_cost={UNIT_REQUESTS: 1},
            timeout=self._timeouts.get(role, _DEFAULT_TIMEOUT),
            log_content=False,
        )

    async def _run(self, entry: CatalogEntry, build: Callable[[CatalogEntry], CallSpec]):
        """Execute on the entry's provider, falling back once if it is down.

        Returns (data, entry actually used, fallback_used).
        """
        fallback = entry.fallback
        fb_entry = entry.with_model(fallback) if fallback else None
        fb_ok = fb_entry is not None and self._has_provider(fb_entry.provider)

        if not self._has_provider(entry.provider):
            if fb_ok:
                logger.warning("LLM provider %r not configured — using fallback %s:%s",
                               entry.provider, fb_entry.provider, fb_entry.model)
                return await self._executor.execute(build(fb_entry)), fb_entry, True
            raise ConfigurationError(f"LLM provider {entry.provider!r} is not configured")
        try:
            return await self._executor.execute(build(entry)), entry, False
        except GatewayError as exc:
            if not (fb_ok and _is_outage(exc)):
                raise
            logger.warning("LLM provider %s:%s down (%s) — using fallback %s:%s",
                           entry.provider, entry.model, type(exc).__name__,
                           fb_entry.provider, fb_entry.model)
            return await self._executor.execute(build(fb_entry)), fb_entry, True

    async def complete(self, req: LLMRequest) -> LLMResponse:
        """One chat completion for ``req.role``. Raises a typed ``GatewayError``."""
        if req.role in MODERATION_ROLES:
            raise ConfigurationError(f"role {req.role!r} is served by moderate(), not complete()")
        correlation_id = req.correlation_id or str(uuid.uuid4())
        start = time.monotonic()
        catalog = await self._catalog.get()
        tier = await self._resolve_tier(req.role, req.guild_id, req.tier_override)
        try:
            entry = catalog.resolve(req.role, tier)
        except KeyError as exc:
            raise ConfigurationError(str(exc)) from None
        if req.tools and not entry.supports_tools:
            raise ConfigurationError(
                f"{entry.provider}:{entry.model} (role {req.role}, tier {tier}) has no tool support"
            )
        if req.response_format == "json" and not entry.supports_json:
            raise ConfigurationError(
                f"{entry.provider}:{entry.model} (role {req.role}, tier {tier}) has no JSON mode"
            )
        max_out = min(req.max_output_tokens or entry.max_output_tokens, entry.max_output_tokens)
        payload = {
            "request": req.model_dump(mode="json"),
            "max_output_tokens": max_out,
        }

        def build(e: CatalogEntry) -> CallSpec:
            return self._spec(entry=e, operation=OP_COMPLETE, payload=payload, role=req.role,
                              tier=tier, version=catalog.version, guild_id=req.guild_id,
                              user_id=req.user_id, correlation_id=correlation_id,
                              feature=req.feature)

        record = dict(operation="complete", role=req.role, feature=req.feature, tier=tier,
                      catalog_version=catalog.version, guild_id=req.guild_id,
                      user_id=req.user_id, correlation_id=correlation_id)
        try:
            reply, used, fallback_used = await self._run(entry, build)
        except Exception as exc:
            self._emit(LLMCallRecord(
                **record, provider=entry.provider, model=entry.model,
                latency_ms=int((time.monotonic() - start) * 1000),
                success=False, error_type=type(exc).__name__,
            ))
            raise
        if not isinstance(reply, ProviderReply):
            reply = ProviderReply.model_validate(reply)

        cost = estimate_cost(used, reply.usage)
        await self._budget.add_spend(req.guild_id, cost)
        latency_ms = int((time.monotonic() - start) * 1000)
        response = LLMResponse(
            text=reply.text,
            tool_calls=reply.tool_calls,
            usage=reply.usage,
            finish_reason=reply.finish_reason,
            provider=used.provider,
            model=reply.model or used.model,
            cost_micros=cost,
            latency_ms=latency_ms,
            tier=tier,
            catalog_version=catalog.version,
            fallback_used=fallback_used,
        )
        self._emit(LLMCallRecord(
            **record, provider=response.provider, model=response.model,
            usage=reply.usage, cost_micros=cost, latency_ms=latency_ms,
            finish_reason=reply.finish_reason, fallback_used=fallback_used,
        ))
        return response

    async def moderate(
        self,
        text: str,
        *,
        guild_id: Optional[int] = None,
        correlation_id: Optional[str] = None,
        user_id: Optional[int] = None,
        feature: Optional[str] = None,
    ) -> ModerationVerdict:
        """Moderation verdict for ``text``. Never degraded by tiers."""
        role = "moderation"
        correlation_id = correlation_id or str(uuid.uuid4())
        start = time.monotonic()
        catalog = await self._catalog.get()
        entry = catalog.resolve(role, TIER_FULL)
        payload = {"text": text}

        def build(e: CatalogEntry) -> CallSpec:
            return self._spec(entry=e, operation=OP_MODERATE, payload=payload, role=role,
                              tier=TIER_FULL, version=catalog.version, guild_id=guild_id,
                              user_id=user_id, correlation_id=correlation_id, feature=feature)

        record = dict(operation="moderate", role=role, feature=feature, tier=TIER_FULL,
                      catalog_version=catalog.version, guild_id=guild_id, user_id=user_id,
                      correlation_id=correlation_id)
        try:
            verdict, used, fallback_used = await self._run(entry, build)
        except Exception as exc:
            self._emit(LLMCallRecord(
                **record, provider=entry.provider, model=entry.model,
                latency_ms=int((time.monotonic() - start) * 1000),
                success=False, error_type=type(exc).__name__,
            ))
            raise
        self._emit(LLMCallRecord(
            **record, provider=used.provider, model=used.model,
            latency_ms=int((time.monotonic() - start) * 1000),
            fallback_used=fallback_used, usage=Usage(),
        ))
        return verdict

    def _emit(self, record: LLMCallRecord) -> None:
        hook = self.on_llm_call
        if hook is None:
            return
        try:
            hook(record)
        except Exception as exc:
            logger.warning("LLM telemetry hook failed (ignored): %s", exc)
