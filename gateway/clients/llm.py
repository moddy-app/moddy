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
degraded.

Server keys (Shades P2-18, ``gateway/llm/keys.py``): when a key provider is
set (``set_guild_key_provider``) and the server has a usable key for the
provider of the role's tier-1 entry, a non-safety call goes on the server's
account — tier 1, no Moddy budget, no fallback provider, no Moddy hard limit
or provider-account rate limit; server quotas still apply. An auth / credit
failure is reported once to the provider, then the call is replayed on Moddy
(``on_failure="fallback"``) or refused (``"pause"``, ``GuildKeyPausedError``).
Safety roles never use a server key. Existing AI features keep ``AIClient`` (``gateway/clients/ai.py``).

Paid credits (Shades P2-19, ``shades/credits.py``): while a paid turn runs, the
context variable :data:`CREDIT_METER` holds its meter. A billable role of that
server then runs at the meter's tier (the server's quality level) and its cost
goes on the meter instead of Moddy's free budget. Nothing set = unchanged.
"""

from __future__ import annotations

import contextvars
import logging
import time
import uuid
from typing import Awaitable, Callable, Optional

from ..errors import (
    APIUnavailableError,
    ConfigurationError,
    GatewayError,
    GatewayTimeoutError,
    GuildKeyPausedError,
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
OP_KEY_CHECK = "llm_key_check"
_DEFAULT_TIMEOUT = 30.0

#: Shades P2-19: the paid turn in progress (``shades.credits.Meter``), None = Moddy pays.
CREDIT_METER: contextvars.ContextVar = contextvars.ContextVar("llm_credit_meter", default=None)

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
        # Server keys (P2-18): object with async lookup(guild_id) -> grant | None
        # and async report_failure(guild_id, provider, kind). None = feature off.
        self._guild_keys = None

    # ------------------------------------------------------------ wiring

    def set_premium_resolver(self, resolver: Optional[PremiumResolver]) -> None:
        """``async (guild_id) -> bool``. Set by the bot (needs ``bot``)."""
        self._premium_resolver = resolver

    def set_telemetry_hook(self, hook: Optional[TelemetryHook]) -> None:
        self.on_llm_call = hook

    def set_guild_key_provider(self, provider) -> None:
        """Server-key lookup (``shades/own_key.py``); None turns server keys off."""
        self._guild_keys = provider

    def set_redis(self, redis) -> None:
        self._catalog.set_redis(redis)
        self._budget.set_redis(redis)

    # ------------------------------------------------------------ reads

    async def catalog(self) -> Catalog:
        return await self._catalog.get()

    async def tier_state(self, guild_id: Optional[int]) -> TierState:
        """Current usage tier of a server (shown in /config and /dev shades inspect).

        A server on its own usable key has no Moddy tier: always tier 1
        (``degraded_reason="own_key"``)."""
        premium = await self._is_premium(guild_id)
        grant = await self._grant("turn", guild_id)
        if grant is not None and grant.usable:
            return TierState(tier=TIER_FULL, spent_micros=0, budget_micros=0,
                             global_pressure=0, premium=premium, degraded_reason="own_key")
        return await self._budget.current(guild_id, premium=premium)

    async def _grant(self, role: str, guild_id: Optional[int]):
        """The server's key grant for a non-safety role, or None. Never raises."""
        provider = self._guild_keys
        if provider is None or guild_id is None or role in SAFETY_ROLES:
            return None
        try:
            return await provider.lookup(guild_id)
        except Exception as exc:  # noqa: BLE001 - a broken lookup = Moddy's account
            logger.warning("Server key lookup failed for guild %s: %s", guild_id,
                           type(exc).__name__)
            return None

    async def guild_key_paused(self, guild_id: Optional[int]) -> bool:
        """True when the server's key failed and it chose ``pause`` (silence)."""
        grant = await self._grant("turn", guild_id)
        return grant is not None and grant.paused

    async def check_key(self, provider: str, secret: str, *, guild_id: int,
                        correlation_id: Optional[str] = None) -> str:
        """Validate a server key with a free provider call, through the executor.

        ``"ok"``, ``"invalid"`` (auth / credit refused) or ``"unavailable"``
        (provider down, not configured…). The key is never logged."""
        from ..llm.keys import classify_failure

        if not self._has_provider(provider):
            return "unavailable"
        spec = CallSpec(
            provider=provider, operation=OP_KEY_CHECK, model=None, payload={}, quota=[],
            call_type="llm_key_check", correlation_id=correlation_id or str(uuid.uuid4()),
            metadata={"guild_id": guild_id, "own_key": True}, timeout=10.0,
            log_content=False, secret=secret)
        try:
            await self._executor.execute(spec)
        except GatewayError as exc:
            return "invalid" if classify_failure(exc) else "unavailable"
        except Exception:  # noqa: BLE001
            return "unavailable"
        return "ok"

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
        meter = CREDIT_METER.get()
        if meter is not None:
            paid = meter.tier_for(role, guild_id)
            if paid is not None:
                return paid
        return (await self.tier_state(guild_id)).tier

    # ------------------------------------------------------------ calls

    def _spec(self, *, entry: CatalogEntry, operation: str, payload: dict, role: str,
              tier: int, version: str, guild_id: Optional[int], user_id: Optional[int],
              correlation_id: str, feature: Optional[str],
              secret: Optional[str] = None) -> CallSpec:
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
                # On a server key Moddy pays nothing: zero prices in the logs.
                "pricing": ({"in": 0, "out": 0, "cached_in": 0} if secret else {
                    "in": entry.price_in_micros,
                    "out": entry.price_out_micros,
                    "cached_in": entry.price_cached_in_micros,
                }),
                **({"own_key": True} if secret else {}),
            },
            # Moddy's provider-account limits do not apply to the server's account.
            rate_cost={} if secret else {UNIT_REQUESTS: 1},
            timeout=self._timeouts.get(role, _DEFAULT_TIMEOUT),
            log_content=False,
            secret=secret,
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
        grant = await self._grant(req.role, req.guild_id)
        if grant is not None:
            if grant.paused:
                raise GuildKeyPausedError(req.guild_id)
            if grant.usable:
                own = await self._complete_own(req, grant, correlation_id)
                if own is not None:
                    return own
        return await self._complete(req, correlation_id)

    async def _complete_own(self, req: LLMRequest, grant,
                            correlation_id: str) -> Optional[LLMResponse]:
        """The call on the server's key; None = not applicable or switched to
        Moddy (``fallback``). Raises ``GuildKeyPausedError`` (``pause``)."""
        from ..llm.keys import classify_failure, redact

        catalog = await self._catalog.get()
        try:
            entry = catalog.resolve(req.role, TIER_FULL)
        except KeyError as exc:
            raise ConfigurationError(str(exc)) from None
        if entry.provider != grant.provider or not self._has_provider(entry.provider):
            return None
        try:
            secret = grant.reveal()
        except Exception as exc:  # noqa: BLE001 - unreadable row / no master key
            logger.warning("Server key of guild %s unreadable (%s): Moddy's account used",
                           req.guild_id, type(exc).__name__)
            return None
        own = entry.with_model(entry.ref)  # same entry, no fallback provider
        try:
            return await self._complete(req, correlation_id, catalog=catalog, entry=own,
                                        tier=TIER_FULL, secret=secret)
        except GatewayError as exc:
            kind = classify_failure(exc)
            if kind is None:
                if isinstance(exc, ProviderError):
                    raise ProviderError(exc.provider, exc.status,
                                        redact(exc.body, secret)) from None
                raise
            try:
                await self._guild_keys.report_failure(req.guild_id, grant.provider, kind)
            except Exception as rep_exc:  # noqa: BLE001
                logger.warning("Server key failure report failed for guild %s: %s",
                               req.guild_id, type(rep_exc).__name__)
            if grant.on_failure == "pause":
                raise GuildKeyPausedError(req.guild_id) from None
            return None
        finally:
            del secret

    async def _complete(self, req: LLMRequest, correlation_id: str, *, catalog=None,
                        entry: Optional[CatalogEntry] = None, tier: Optional[int] = None,
                        secret: Optional[str] = None) -> LLMResponse:
        start = time.monotonic()
        if catalog is None:
            catalog = await self._catalog.get()
        if tier is None:
            tier = await self._resolve_tier(req.role, req.guild_id, req.tier_override)
        if entry is None:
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
            # Thinking settings belong to the entry that serves the call (the
            # fallback may have none); their headroom raises the hard cap the
            # spend limit reserves on, so the bound stays true.
            entry_payload = payload
            if e.reasoning is not None:
                entry_payload = {**payload, "reasoning": e.reasoning.payload(),
                                 "max_output_tokens": max_out + e.reasoning.headroom_tokens}
            return self._spec(entry=e, operation=OP_COMPLETE, payload=entry_payload, role=req.role,
                              tier=tier, version=catalog.version, guild_id=req.guild_id,
                              user_id=req.user_id, correlation_id=correlation_id,
                              feature=req.feature, secret=secret)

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

        # A server key costs Moddy nothing: no Moddy spend, no Moddy budget.
        cost = 0 if secret else estimate_cost(used, reply.usage)
        meter = None if secret or req.tier_override is not None else CREDIT_METER.get()
        if meter is not None and meter.charge(req.role, req.guild_id, tier, used.model,
                                              reply.usage, cost):
            pass  # paid by the server's credits (P2-19): not Moddy's free budget
        elif not secret:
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
            reasoning=list(reply.reasoning or []),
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
