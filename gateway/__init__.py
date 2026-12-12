"""
Moddy API Gateway — centralized client for all external API calls.

All OpenAI, DeepL, Groq and Google Vision calls go through this package. No module calls
provider APIs directly. The gateway enforces quotas and provider-account
rate limits, adds resilience, and logs every request to both a staff webhook
and the api_calls PG table.

Usage (from any cog or module):
    result = await bot.gateway.ai.chat(
        system=..., user=..., model="gpt-5.6-luna",
        quota=[QuotaTarget.guild(guild_id, "ban_reason")],
        call_type="ban_reason",
        metadata={"guild_id": guild_id, "user_id": user_id},
    )

    out = await bot.gateway.translation.translate(
        text, target_lang="EN-US",
        quota=[QuotaTarget.user(user_id, "translation")],
        call_type="translation",
        metadata={"user_id": user_id},
    )

    result = await bot.gateway.transcription.transcribe(
        audio_bytes, filename="voice-message.ogg", duration_hint=12.4,
        quota=[QuotaTarget.user(user_id, "voice_transcription")],
        call_type="voice_transcription",
        metadata={"guild_id": guild_id, "user_id": user_id},
    )

    verdict = await bot.gateway.vision.safe_search(
        image_bytes, mime="image/png",
        quota=[QuotaTarget.guild(guild_id, "automod_safesearch")],
        call_type="automod_safesearch",
    )
"""

from __future__ import annotations
import logging
from typing import Optional

from .config import GatewayConfig
from .errors import (
    GatewayError,
    QuotaExceededError,
    RateLimitError,
    ModelRateLimitError,
    APIUnavailableError,
    GatewayTimeoutError,
    ProviderError,
    ConfigurationError,
)
from .ratelimit import RateRule, UNIT_AUDIO_SECONDS, UNIT_REQUESTS
from .spec import CallSpec, QuotaTarget, QuotaScope, QuotaPlan

# Named `_log`, not `logger` — `Gateway.start()` below does
# `from .logger import GatewayLogger`, and that import binds the
# `gateway.logger` submodule onto this package's namespace, which would
# silently overwrite a global literally named `logger`.
_log = logging.getLogger("moddy.gateway")

__all__ = [
    "Gateway",
    "GatewayConfig",
    "QuotaTarget",
    "QuotaScope",
    "QuotaPlan",
    "RateRule",
    "UNIT_REQUESTS",
    "UNIT_AUDIO_SECONDS",
    "GatewayError",
    "QuotaExceededError",
    "RateLimitError",
    "ModelRateLimitError",
    "APIUnavailableError",
    "GatewayTimeoutError",
    "ProviderError",
    "ConfigurationError",
]


class Gateway:
    """Central API gateway. Lives on ``bot.gateway``.

    Create in ``bot.__init__``, call ``await gateway.start(...)`` in
    ``setup_hook`` once Redis and DB pool are ready.
    """

    def __init__(self, config: Optional[GatewayConfig] = None):
        self.config = config or GatewayConfig.from_env()
        self._started = False

        # Populated by start()
        self._adapters: dict = {}
        self._quota = None
        self._ratelimiter = None
        self._cb = None
        self._gw_logger = None
        self._executor = None
        self._ai_suspension = None

        # Public clients (available after start())
        self.ai = None
        self.translation = None
        self.transcription = None
        self.vision = None
        self.saucenao = None
        self.tracemoe = None
        self.virustotal = None
        self.urlscan = None
        self.cloudconvert = None
        self.provenance = None
        # Joke sources for Shades (P2-14): Blagues API (token) + JokeAPI (keyless).
        self.jokes = None
        # Neutral LLM layer (gateway/llm/): None when the catalogue is invalid.
        self.llm = None
        self._guard = None   # Shades guardrails (P2-16): built on first use
        self._redis = None

    def rebind(self, redis=None, pool=None) -> None:
        """Hand the gateway a Redis client / DB pool that came up after start().

        Redis or Postgres that were down at boot leave None inside the quota
        manager, rate limiter and logger (they fail open); when the dependency
        recovers, the bot calls this so they use it again. A no-op before
        start() or for an argument left as None.
        """
        llm = getattr(self, "llm", None)
        if redis is not None and llm is not None:
            llm.set_redis(redis)
        if redis is not None:
            self._redis = redis
            if getattr(self, "_guard", None) is not None:
                self._guard._redis = redis
        hard = getattr(self, "_hard_limit", None)
        if redis is not None and hard is not None:
            hard.set_redis(redis)
        for component in (self._quota, self._ratelimiter, self._gw_logger):
            if component is None:
                continue
            if redis is not None and hasattr(component, "_redis"):
                component._redis = redis
            if pool is not None and hasattr(component, "_pool"):
                component._pool = pool

    def set_ai_suspension_check(self, check) -> None:
        """Refuse every AI call carrying a GUILD quota target of a guild for
        which ``await check(guild_id: str)`` is True (``AISuspendedError``).
        Set by Shades (``shades/blocks.py``); may be called before start()."""
        self._ai_suspension = check
        if self._executor is not None:
            self._executor.set_ai_suspension_check(check)

    async def start(self, redis, pool, tech_logger=None, stats=None) -> None:
        """Boot the gateway. Call after Redis + DB pool are ready."""
        from .quota import QuotaManager
        from .ratelimit import RateLimiter
        from .resilience import CircuitBreaker
        from .logger import GatewayLogger
        from .executor import GatewayExecutor
        from .clients.ai import AIClient
        from .clients.translation import TranslationClient
        from .clients.transcription import TranscriptionClient
        from .clients.vision import VisionClient
        from .adapters.openai import OpenAIAdapter
        from .adapters.deepl import DeepLAdapter
        from .adapters.groq import GroqAdapter
        from .adapters.google_vision import GoogleVisionAdapter
        from .adapters.saucenao import SauceNAOAdapter
        from .adapters.tracemoe import TraceMoeAdapter
        from .clients.image_search import SauceNAOClient, TraceMoeClient
        from .adapters.virustotal import VirusTotalAdapter
        from .adapters.urlscan import UrlscanAdapter
        from .clients.web_security import UrlscanClient, VirusTotalClient
        from .adapters.cloudconvert import CloudConvertAdapter
        from .clients.conversion import CloudConvertClient
        from .clients.provenance import ProvenanceClient

        self._quota = QuotaManager(redis, pool)
        self._ratelimiter = RateLimiter(redis, self.config.model_rate_limits)
        self._cb = CircuitBreaker(
            failure_threshold=self.config.cb_failure_threshold,
            cooldown=self.config.cb_cooldown,
        )
        self._gw_logger = GatewayLogger(redis, pool, self.config, tech_logger, stats)

        if self.config.openai_api_key:
            try:
                adapter = OpenAIAdapter(self.config.openai_api_key)
                await adapter.start()
                self._adapters["openai"] = adapter
            except Exception as exc:
                _log.error("OpenAI adapter failed to start: %s", exc)
        else:
            _log.warning("OPENAI_API_KEY not set — OpenAI adapter disabled")

        if self.config.deepl_api_key:
            try:
                adapter = DeepLAdapter(
                    self.config.deepl_api_key, free=self.config.deepl_free
                )
                await adapter.start()
                self._adapters["deepl"] = adapter
            except Exception as exc:
                _log.error("DeepL adapter failed to start: %s", exc)
        else:
            _log.warning("DEEPL_API_KEY not set — DeepL adapter disabled")

        if self.config.groq_api_key:
            try:
                adapter = GroqAdapter(self.config.groq_api_key)
                await adapter.start()
                self._adapters["groq"] = adapter
            except Exception as exc:
                _log.error("Groq adapter failed to start: %s", exc)
        else:
            _log.warning("GROQ_API_KEY not set — Groq adapter disabled")

        if self.config.google_vision_api_key:
            try:
                adapter = GoogleVisionAdapter(self.config.google_vision_api_key)
                await adapter.start()
                self._adapters["google_vision"] = adapter
            except Exception as exc:
                _log.error("Google Vision adapter failed to start: %s", exc)
        else:
            _log.warning("GOOGLE_VISION_API_KEY not set — Google Vision adapter disabled")

        # Reverse image search (/sauce). SauceNAO needs a key; trace.moe works
        # anonymously (the key only raises its quota), so it always starts.
        if self.config.saucenao_api_key:
            try:
                adapter = SauceNAOAdapter(self.config.saucenao_api_key)
                await adapter.start()
                self._adapters["saucenao"] = adapter
            except Exception as exc:
                _log.error("SauceNAO adapter failed to start: %s", exc)
        else:
            _log.warning("SAUCENAO_API_KEY not set — SauceNAO adapter disabled")
        try:
            adapter = TraceMoeAdapter(self.config.tracemoe_api_key)
            await adapter.start()
            self._adapters["tracemoe"] = adapter
        except Exception as exc:
            _log.error("trace.moe adapter failed to start: %s", exc)

        # Link reputation (/link-check). Both are optional: without a key the
        # command still answers with its local checks and says what is missing.
        if self.config.virustotal_api_key:
            try:
                adapter = VirusTotalAdapter(self.config.virustotal_api_key)
                await adapter.start()
                self._adapters["virustotal"] = adapter
            except Exception as exc:
                _log.error("VirusTotal adapter failed to start: %s", exc)
        else:
            _log.warning("VIRUSTOTAL_API_KEY not set — VirusTotal adapter disabled")
        if self.config.urlscan_api_key:
            try:
                adapter = UrlscanAdapter(self.config.urlscan_api_key)
                await adapter.start()
                self._adapters["urlscan"] = adapter
            except Exception as exc:
                _log.error("urlscan adapter failed to start: %s", exc)
        else:
            _log.warning("URLSCAN_API_KEY not set — urlscan adapter disabled")
        # Office documents / ebooks for /convert: optional, the feature is hidden
        # (not broken) when the key is absent.
        if self.config.cloudconvert_api_key:
            try:
                adapter = CloudConvertAdapter(self.config.cloudconvert_api_key)
                await adapter.start()
                self._adapters["cloudconvert"] = adapter
            except Exception as exc:
                _log.error("CloudConvert adapter failed to start: %s", exc)
        else:
            _log.warning("CLOUDCONVERT_API_KEY not set — CloudConvert adapter disabled")
        # Optional second OpenAI-compatible provider for the neutral LLM layer
        # (OpenRouter, vLLM, …), referred to by name in gateway/llm/catalog.json.
        if self.config.llm_compat_name and self.config.llm_compat_base_url:
            from .adapters.openai_compat import OpenAICompatAdapter
            name = self.config.llm_compat_name
            if name in self._adapters:
                _log.error("LLM_COMPAT_NAME %r collides with an existing adapter — ignored", name)
            else:
                try:
                    adapter = OpenAICompatAdapter(
                        name, self.config.llm_compat_api_key, self.config.llm_compat_base_url
                    )
                    await adapter.start()
                    self._adapters[name] = adapter
                except Exception as exc:
                    _log.error("OpenAI-compatible adapter %r failed to start: %s", name, exc)

        # Amazon Bedrock (Converse API, API key as a bearer token) for the
        # neutral LLM layer, referred to as provider "bedrock" in the catalogue.
        if self.config.bedrock_api_key and "bedrock" in self._adapters:
            _log.error("LLM_COMPAT_NAME 'bedrock' collides with the Bedrock adapter — Bedrock ignored")
        elif self.config.bedrock_api_key:
            from .adapters.bedrock import BedrockAdapter
            try:
                adapter = BedrockAdapter(
                    self.config.bedrock_api_key, self.config.bedrock_region,
                    prompt_cache=self.config.bedrock_prompt_cache,
                    tail_cache=self.config.bedrock_tail_cache,
                )
                await adapter.start()
                self._adapters["bedrock"] = adapter
            except Exception as exc:
                _log.error("Bedrock adapter failed to start: %s", exc)

        # Joke sources (Shades P2-14). Blagues API needs a token tied to a Discord
        # account (BLAGUES_API_TOKEN, disabled without it); JokeAPI needs no key.
        if self.config.blagues_api_token:
            from .adapters.blagues import BlaguesAdapter
            try:
                adapter = BlaguesAdapter(self.config.blagues_api_token)
                await adapter.start()
                self._adapters["blagues"] = adapter
            except Exception as exc:
                _log.error("Blagues API adapter failed to start: %s", exc)
        if self.config.jokeapi_enabled:
            from .adapters.jokeapi import JokeAPIAdapter
            try:
                adapter = JokeAPIAdapter()
                await adapter.start()
                self._adapters["jokeapi"] = adapter
            except Exception as exc:
                _log.error("JokeAPI adapter failed to start: %s", exc)

        # Shades guardrail detectors (P2-16, PLAN §8.9): off without their
        # settings (only read when SHADES_ENABLED is on), no log line otherwise.
        await self._start_guard_adapters()

        from .hardlimit import HardSpendLimit
        self._hard_limit = HardSpendLimit(redis, self.config.llm_hard_limit_micros)
        _log.info("LLM hard spend limit: %.2f USD/day",
                  self.config.llm_hard_limit_micros / 1_000_000)
        self._executor = GatewayExecutor(
            adapters=self._adapters,
            quota=self._quota,
            circuit_breaker=self._cb,
            gw_logger=self._gw_logger,
            config=self.config,
            ratelimiter=self._ratelimiter,
            hard_limit=self._hard_limit,
        )
        self._executor.set_ai_suspension_check(self._ai_suspension)

        self.ai = AIClient(self._executor)
        self.translation = TranslationClient(self._executor)
        self.transcription = TranscriptionClient(self._executor)
        self.vision = VisionClient(self._executor)
        self.saucenao = SauceNAOClient(self._executor)
        self.tracemoe = TraceMoeClient(self._executor)
        self.virustotal = VirusTotalClient(self._executor)
        self.urlscan = UrlscanClient(self._executor)
        self.cloudconvert = CloudConvertClient(self._executor)
        # OpenAI's C2PA + SynthID check (AI detector). Same OpenAI adapter.
        self.provenance = ProvenanceClient(self._executor)
        from .clients.jokes import JokesClient
        self.jokes = JokesClient(self._executor)
        self.llm = self._build_llm_client(redis)
        self._redis = redis
        self._guard = None

        self._gw_logger.start()
        self._started = True
        _log.info(
            "Gateway started — adapters: %s",
            list(self._adapters) or ["none"],
        )

    async def _start_guard_adapters(self) -> None:
        cfg = self.config
        if cfg.bedrock_guardrail_id:
            from .adapters.bedrock_guardrails import BedrockGuardrailsAdapter
            try:
                adapter = BedrockGuardrailsAdapter(
                    cfg.bedrock_api_key, cfg.bedrock_guardrail_id,
                    cfg.bedrock_guardrail_version, cfg.bedrock_guardrail_region)
                await adapter.start()
                self._adapters["bedrock_guardrails"] = adapter
            except Exception as exc:
                _log.error("Bedrock Guardrails adapter failed to start: %s", exc)
        if cfg.azure_content_safety_endpoint:
            from .adapters.azure_content_safety import AzureContentSafetyAdapter
            try:
                adapter = AzureContentSafetyAdapter(cfg.azure_content_safety_endpoint,
                                                    cfg.azure_content_safety_key)
                await adapter.start()
                self._adapters["azure_content_safety"] = adapter
            except Exception as exc:
                _log.error("Azure Content Safety adapter failed to start: %s", exc)

    @property
    def guard(self):
        """``bot.gateway.guard`` (Shades P2-16): built on first use, None before start."""
        if getattr(self, "_guard", None) is None and getattr(self, "_executor", None) is not None:
            from .clients.guard import GuardClient
            self._guard = GuardClient(self._executor, redis=getattr(self, "_redis", None),
                                      llm=getattr(self, "llm", None))
        return self._guard

    def _build_llm_client(self, redis):
        """The neutral LLM client, or None (logged) if the catalogue is invalid."""
        from .clients.llm import LLMClient
        from .llm.catalog import CatalogError, CatalogStore, load_file
        from .llm.tiers import BudgetTracker

        try:
            catalog = load_file()
        except CatalogError as exc:
            _log.error("LLM catalogue invalid — bot.gateway.llm disabled: %s", exc)
            return None
        cfg = self.config
        budget = BudgetTracker(
            redis,
            free_budget_micros=cfg.llm_budget_free_micros,
            premium_budget_micros=cfg.llm_budget_premium_micros,
            global_budget_micros=cfg.llm_global_budget_micros,
            hard_cap_pct=cfg.llm_hard_cap_pct,
            hysteresis_pct=cfg.llm_hysteresis_pct,
            global_soft_pct=cfg.llm_global_soft_pct,
        )
        return LLMClient(
            self._executor,
            CatalogStore(redis, catalog),
            budget,
            has_provider=lambda name: name in self._adapters,
            timeouts=cfg.llm_timeouts,
        )

    def llm_available(self) -> bool:
        """The neutral LLM layer is up: valid catalogue and at least one of its providers configured."""
        if self.llm is None:
            return False
        try:
            providers = {e.provider for e in self.llm._catalog.current.entries()}
        except Exception:
            return False
        return any(p in self._adapters for p in providers)

    async def stop(self) -> None:
        if self._gw_logger:
            await self._gw_logger.stop()
        for name, adapter in self._adapters.items():
            try:
                await adapter.stop()
            except Exception as exc:
                _log.warning("Error stopping %s adapter: %s", name, exc)
        self._started = False
        _log.info("Gateway stopped")

    @property
    def available(self) -> bool:
        return self._started and self._executor is not None

    def openai_available(self) -> bool:
        return "openai" in self._adapters

    def deepl_available(self) -> bool:
        return "deepl" in self._adapters

    def groq_available(self) -> bool:
        return "groq" in self._adapters

    def google_vision_available(self) -> bool:
        return "google_vision" in self._adapters

    def saucenao_available(self) -> bool:
        return "saucenao" in self._adapters

    def tracemoe_available(self) -> bool:
        return "tracemoe" in self._adapters

    def virustotal_available(self) -> bool:
        return "virustotal" in self._adapters

    def urlscan_available(self) -> bool:
        return "urlscan" in self._adapters
    def cloudconvert_available(self) -> bool:
        return "cloudconvert" in self._adapters

    async def quota_available(self, target: "QuotaTarget") -> bool:
        """Convenience check for consumer-side availability gating."""
        if self._quota is None:
            return True
        return await self._quota.available(target)

    async def rate_limit_usage(self, provider: str, model: str) -> list:
        """Current provider-account rate-limit usage — staff diagnostics."""
        if self._ratelimiter is None:
            return []
        return await self._ratelimiter.snapshot(provider, model)
