from __future__ import annotations
import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

from .spec import CallSpec, QuotaScope
from .errors import AISuspendedError, GatewayError, ConfigurationError
from .quota import QuotaManager
from .ratelimit import RateLimiter, Reservation
from .hardlimit import (AttemptLedger, HardLimitError, HardSpendLimit,
                        LIMITED_OPERATIONS, METADATA_KEY)
from .resilience import CircuitBreaker, retry_with_backoff
from .logger import GatewayLogger
from .config import GatewayConfig

logger = logging.getLogger("moddy.gateway.executor")

#: Operations that call an AI model: refused for a guild suspended from AI
#: features by the Moddy team (Shades, PLAN §8.7 a bis). Translation (DeepL),
#: search, link scans and file conversion are not AI-model features here.
AI_OPERATIONS = frozenset({
    "chat", "embed", "vision", "safe_search", "document_text", "content_provenance",
    "transcribe", "llm_complete", "llm_moderate",
})

SuspensionCheck = Callable[[str], Awaitable[bool]]


class GatewayExecutor:
    """Single execution path for all external API calls.

    Pipeline per call:
      1. Quota check (all targets must pass before the call is made)
      2. Provider rate-limit reservation (released again if the call fails)
      3. Resilience: timeout + retry/backoff + circuit breaker
      4. Provider dispatch
      5. Quota consume + rate-limit reconciliation (after success only)
      6. Log (always, regardless of outcome)
    """

    def __init__(
        self,
        adapters: dict,
        quota: QuotaManager,
        circuit_breaker: CircuitBreaker,
        gw_logger: GatewayLogger,
        config: GatewayConfig,
        ratelimiter: Optional[RateLimiter] = None,
        hard_limit: Optional[HardSpendLimit] = None,
    ):
        self._adapters = adapters
        # Paid LLM calls are refused when this is None (fail closed).
        self._hard_limit = hard_limit
        self._quota = quota
        self._cb = circuit_breaker
        self._logger = gw_logger
        self._config = config
        self._ratelimiter = ratelimiter
        self._ai_suspension: Optional[SuspensionCheck] = None

    def set_ai_suspension_check(self, check: Optional[SuspensionCheck]) -> None:
        """``async check(guild_id: str) -> bool``; None turns the check off."""
        self._ai_suspension = check

    async def _check_ai_suspension(self, spec: CallSpec) -> None:
        check = self._ai_suspension
        if check is None or spec.operation not in AI_OPERATIONS or not spec.quota:
            return
        for target in spec.quota:
            if target.scope != QuotaScope.GUILD or not target.key:
                continue
            try:
                suspended = await check(target.key)
            except Exception as exc:  # noqa: BLE001 - a broken check never blocks AI
                logger.warning("AI suspension check failed: %s", exc)
                return
            if suspended:
                raise AISuspendedError(target.key)

    def _timeout_for(self, operation: str) -> float:
        return {
            "embed": self._config.timeout_embed,
            "chat": self._config.timeout_chat,
            "translate": self._config.timeout_translate,
            "transcribe": self._config.timeout_transcribe,
            "vision": self._config.timeout_vision,
            "safe_search": self._config.timeout_vision,
            "document_text": self._config.timeout_vision,
            "content_provenance": self._config.timeout_vision,
            "search": self._config.timeout_search,
            # /link-check: VirusTotal and urlscan.io
            "url_report": self._config.timeout_search,
            "url_submit": self._config.timeout_search,
            "analysis": self._config.timeout_search,
            "scan_submit": self._config.timeout_search,
            "scan_result": self._config.timeout_scan,
            "convert": self._config.timeout_convert,
        }.get(operation, 30.0)

    async def execute(self, spec: CallSpec) -> Any:
        adapter = self._adapters.get(spec.provider)
        if adapter is None:
            raise ConfigurationError(
                f"No adapter for provider {spec.provider!r}. "
                f"Available: {list(self._adapters)}"
            )

        # 0. Guild suspended from AI features by the Moddy team (no network call)
        await self._check_ai_suspension(spec)

        # 1. Check quotas (no network call if any limit is exceeded)
        if spec.quota:
            await self._quota.check_all(spec.quota)

        # 1 bis. Hard daily spend limit on paid LLM calls: the worst case of
        #    every possible attempt is reserved atomically, or the call is
        #    refused here, before any network call (gateway/hardlimit.py).
        hard = None
        ledger: Optional[AttemptLedger] = None
        if spec.operation in LIMITED_OPERATIONS and spec.secret is None:
            if self._hard_limit is None:
                raise HardLimitError("no hard limit configured — paid LLM calls refused")
            hard = await self._hard_limit.reserve(spec, self._config.max_retries + 1)
            ledger = AttemptLedger(hard.per_attempt)
            spec.metadata = {**(spec.metadata or {}), METADATA_KEY: hard.id}

        # 2. Reserve against our provider-account rate limits. Debited up front
        #    so concurrent calls cannot collectively overshoot; released below
        #    if the call ends up failing. A retried call is billed once, not
        #    once per attempt — retries only happen on 429/5xx, where the
        #    provider itself did not serve the request.
        reservation = Reservation()
        try:
            if spec.rate_cost and self._ratelimiter is not None:
                reservation = await self._ratelimiter.acquire(
                    spec.provider, spec.model, spec.rate_cost
                )
        except BaseException:
            if hard is not None:
                await self._hard_limit.settle(hard, 0)
            raise

        async def _attempt():
            if ledger is None:
                return await adapter.execute(spec)
            try:
                return await adapter.execute(spec)
            except BaseException as exc:  # incl. the timeout's cancellation
                ledger.failed(exc)
                raise

        start = time.monotonic()
        attempts = 0
        tokens = (0, 0, 0)
        tokens_cached = 0
        error_type: Optional[str] = None
        response_data: Any = None

        try:
            adapter_result, attempts = await retry_with_backoff(
                _attempt,
                max_retries=self._config.max_retries,
                base_delay=self._config.retry_base_delay,
                provider=spec.provider,
                operation=(spec.operation if spec.secret is None else
                           f"{spec.operation}:own:{(spec.metadata or {}).get('guild_id')}"),
                circuit_breaker=self._cb,
                timeout=spec.timeout or self._timeout_for(spec.operation),
            )

            tokens = (
                adapter_result.tokens_prompt,
                adapter_result.tokens_completion,
                adapter_result.tokens_total,
            )
            tokens_cached = getattr(adapter_result, "tokens_cached", 0) or 0
            response_data = adapter_result.data
            if hard is not None:
                # Settled first: nothing below may lose the served cost.
                await self._hard_limit.settle(hard, ledger.total(
                    spec, (tokens[0], tokens[1], tokens_cached)))
                hard = None

            # Consume quotas on success, and correct the rate-limit reservation
            # now that the provider has reported what the call really cost.
            if spec.quota:
                await self._quota.consume_all(spec.quota)
            await reservation.reconcile(adapter_result.rate_cost)

            return adapter_result.data

        except GatewayError as exc:
            error_type = type(exc).__name__
            await reservation.release()
            raise
        except Exception as exc:
            error_type = type(exc).__name__
            await reservation.release()
            raise
        finally:
            if hard is not None:
                # Failed (or cancelled) call: what may have been billed unseen.
                await self._hard_limit.settle(hard, ledger.total(spec, None))
            latency_ms = int((time.monotonic() - start) * 1000)
            try:
                await self._logger.record(
                    spec,
                    success=error_type is None,
                    latency_ms=latency_ms,
                    attempts=max(attempts, 1),
                    tokens_prompt=tokens[0],
                    tokens_completion=tokens[1],
                    tokens_total=tokens[2],
                    error_type=error_type,
                    request_payload=spec.payload if spec.log_content else None,
                    response_data=response_data if spec.log_content else None,
                    tokens_cached=tokens_cached,
                )
            except Exception as log_exc:
                logger.debug("Logger.record failed: %s", log_exc)
