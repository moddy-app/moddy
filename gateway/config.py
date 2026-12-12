from __future__ import annotations
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .hardlimit import ENV_NAME as HARD_LIMIT_ENV, parse_limit_usd
from .ratelimit import (
    CALENDAR_MONTH,
    DAY,
    HOUR,
    MINUTE,
    MONTH,
    RateRule,
    UNIT_AUDIO_SECONDS,
    UNIT_REQUESTS,
)


def _int_env(name: str, default: int) -> int:
    """Read an int env var, falling back to `default` on anything unparseable."""
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _whisper_turbo_rules() -> List[RateRule]:
    """Provider-account limits for ``whisper-large-v3-turbo``.

    These mirror the Groq console (*Configure Model Limits*). They are global
    (not per guild or per user) and are enforced before any call leaves the bot
    — see ``gateway/ratelimit.py``. Raise them here (or via the env vars) the
    day the account tier changes.
    """
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE,
                 _int_env("GROQ_WHISPER_RPM", 20)),
        RateRule("rpd", UNIT_REQUESTS, DAY,
                 _int_env("GROQ_WHISPER_RPD", 2_000)),
        RateRule("ash", UNIT_AUDIO_SECONDS, HOUR,
                 _int_env("GROQ_WHISPER_AUDIO_SECONDS_PER_HOUR", 7_200)),
        RateRule("asd", UNIT_AUDIO_SECONDS, DAY,
                 _int_env("GROQ_WHISPER_AUDIO_SECONDS_PER_DAY", 28_800)),
    ]


def _openai_rpm_rules(env_name: str, default_rpm: int) -> List[RateRule]:
    """Request-per-minute cap mirroring the OpenAI console (*Limits* page).

    Only RPM is enforced here (not TPM): estimating tokens before the call
    would need a tokenizer, and RPM alone is enough to stop the bot from
    bursting past what the account tier allows.
    """
    return [RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env(env_name, default_rpm))]


def _openai_provenance_rules(prefix: str, rpm: int, rpd: int) -> List[RateRule]:
    """OpenAI Content Provenance checks (``/v1/content_provenance_checks``).

    OpenAI documents the endpoint's limits as *strict* without publishing
    numbers (they show on the org's *Limits* page; higher limits are granted
    on application). The defaults stay well below anything plausible: set the
    env vars to the console values. Two accounting keys share the account —
    ``content_provenance`` (``/ai-check``, the details button) and
    ``content_provenance_auto`` (the module, opt-in per server) — so automatic
    checks can never eat the budget of an explicit request. Keep their sum
    under the real limit.
    """
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env(f"{prefix}_RPM", rpm)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env(f"{prefix}_RPD", rpd)),
    ]


def _google_vision_monthly_rules(env_name: str, default: int) -> List[RateRule]:
    """Google Vision free tier: ``default`` units per calendar month, per feature.

    The window follows the calendar month in Pacific time (Google's billing
    clock) and the rule is **fail-closed**: past the allowance every unit is
    billed, so a Redis outage must refuse the call rather than let it through.
    """
    return [RateRule(
        "rpmo", UNIT_REQUESTS, MONTH, _int_env(env_name, default),
        calendar=CALENDAR_MONTH, fail_closed=True,
    )]


def _saucenao_rules() -> List[RateRule]:
    """SauceNAO account limits: a 30-second burst window and a daily cap.

    Defaults are deliberately below what a free account is documented to allow
    (third-party wrappers quote 6-8 searches per 30 s and 100-200 per day;
    SauceNAO's own page is the reference — check it before raising them). Raise
    them here or via the env vars when the account tier changes.
    """
    return [
        RateRule("r30s", UNIT_REQUESTS, 30, _int_env("SAUCENAO_PER_30S", 6)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("SAUCENAO_PER_DAY", 100)),
    ]


def _tracemoe_rules() -> List[RateRule]:
    """trace.moe quota: 100 searches a month anonymously, more with a key.

    The anonymous allowance is shared by every Moddy user (one IP), so the rule
    is a calendar-month counter in UTC. With ``TRACEMOE_API_KEY`` set the
    default rises to 1000 — set ``TRACEMOE_MONTHLY`` to the account's real quota.
    """
    default = 1_000 if os.environ.get("TRACEMOE_API_KEY") else 100
    return [
        RateRule("rpmo", UNIT_REQUESTS, MONTH, _int_env("TRACEMOE_MONTHLY", default),
                 calendar=CALENDAR_MONTH, tz="UTC"),
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("TRACEMOE_PER_MINUTE", 30)),
    ]


def _virustotal_rules() -> List[RateRule]:
    """VirusTotal public API (free key): 4 requests a minute, 500 a day.

    The three operations (report, submit, analysis) share one budget — the
    limit is per API key. The free tier forbids commercial use: see
    docs/features/TOOLS_WEB.md before pointing a premium plan at it.
    """
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("VIRUSTOTAL_PER_MINUTE", 4)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("VIRUSTOTAL_PER_DAY", 500)),
    ]


def _urlscan_scan_rules() -> List[RateRule]:
    """urlscan.io scan submissions (unlisted visibility, free account)."""
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("URLSCAN_SCAN_PER_MINUTE", 10)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("URLSCAN_SCAN_PER_DAY", 400)),
    ]


def _urlscan_result_rules() -> List[RateRule]:
    """urlscan.io result retrievals (one gateway call = one polling loop)."""
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("URLSCAN_RESULT_PER_MINUTE", 60)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("URLSCAN_RESULT_PER_DAY", 4_000)),
    ]


def _cloudconvert_rules() -> List[RateRule]:
    """CloudConvert account limits: a burst cap and the daily free allowance.

    The free plan gives 25 conversions a day; past that every conversion spends
    paid credits, so the daily rule is **fail-closed** and defaults to the free
    allowance. Raise ``CLOUDCONVERT_PER_DAY`` once a credit pack is bought.
    """
    return [
        RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("CLOUDCONVERT_PER_MINUTE", 10)),
        RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("CLOUDCONVERT_PER_DAY", 25), fail_closed=True),
    ]


def _default_model_rate_limits() -> Dict[Tuple[str, str], List[RateRule]]:
    """(provider, model) → the rules enforced for it. Add new models here.

    OpenAI values mirror the org's Tier 1 limits (platform.openai.com →
    Limits → Rate limits) as of 2026-09-02. Raise them here (or via the env
    vars) the day the account tier changes.
    """
    return {
        ("groq", "whisper-large-v3-turbo"): _whisper_turbo_rules(),
        ("openai", "text-embedding-3-small"): _openai_rpm_rules(
            "OPENAI_EMBED_RPM", 3_000
        ),
        ("openai", "gpt-5.6-luna"): _openai_rpm_rules("OPENAI_NANO_RPM", 500),
        ("openai", "gpt-4.1-mini"): _openai_rpm_rules("OPENAI_MINI_RPM", 500),
        # AI detector: OpenAI's C2PA + SynthID check. On-demand and automatic
        # are accounted separately (see _openai_provenance_rules).
        ("openai", "content_provenance"): _openai_provenance_rules(
            "OPENAI_PROVENANCE", 10, 500
        ),
        ("openai", "content_provenance_auto"): _openai_provenance_rules(
            "OPENAI_PROVENANCE_AUTO", 10, 1_000
        ),
        # Google Vision has no model: rules are keyed on the billed feature.
        ("google_vision", "safe_search"): _google_vision_monthly_rules(
            "GOOGLE_VISION_SAFESEARCH_MONTHLY", 1_000
        ),
        # Profile avatars / banners: the SAME Google API (SafeSearch), accounted on
        # its own key so member-profile checks and message images never starve
        # each other. The adapter still calls the real "safe_search" operation —
        # only the rate-limit accounting key differs (see VisionClient).
        ("google_vision", "safe_search_profile"): _google_vision_monthly_rules(
            "GOOGLE_VISION_SAFESEARCH_PROFILE_MONTHLY", 1_000
        ),
        ("google_vision", "document_text"): _google_vision_monthly_rules(
            "GOOGLE_VISION_OCR_MONTHLY", 1_000
        ),
        # Reverse image search (/sauce). The operation is the model key.
        ("saucenao", "search"): _saucenao_rules(),
        ("tracemoe", "search"): _tracemoe_rules(),
        # /link-check reputation (VirusTotal: one budget for every operation) and
        # sandboxed scan (urlscan: submit and result are counted separately).
        ("virustotal", "public_api"): _virustotal_rules(),
        ("urlscan", "scan"): _urlscan_scan_rules(),
        ("urlscan", "result"): _urlscan_result_rules(),
        # Office documents / ebooks conversion (/convert, cloud path only).
        ("cloudconvert", "convert"): _cloudconvert_rules(),
        # Shades guardrails (P2-16): prudent caps on Moddy's own accounts.
        ("bedrock_guardrails", "bedrock_guardrails"): [
            RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("BEDROCK_GUARDRAIL_PER_MINUTE", 300)),
        ],
        ("azure_content_safety", "azure_content_safety"): [
            RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("AZURE_CONTENT_SAFETY_PER_MINUTE", 300)),
        ],
        # Joke sources (Shades P2-14). Blagues API publishes no limit: prudent caps.
        # JokeAPI allows 120 requests a minute per client (its docs): we stay below.
        ("blagues", "random"): [
            RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("BLAGUES_PER_MINUTE", 20)),
            RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("BLAGUES_PER_DAY", 2_000)),
        ],
        ("jokeapi", "random"): [
            RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("JOKEAPI_PER_MINUTE", 60)),
        ],
        # Neutral LLM layer — moderation (Shades input/output). OpenAI announces
        # the moderation endpoint as free; its price and limits are NOT verified
        # (PLAN §8.3), so the caps stay prudent. Raise them from the console.
        ("openai", "omni-moderation-latest"): [
            RateRule("rpm", UNIT_REQUESTS, MINUTE, _int_env("OPENAI_MODERATION_RPM", 100)),
            RateRule("rpd", UNIT_REQUESTS, DAY, _int_env("OPENAI_MODERATION_RPD", 20_000)),
        ],
    }


# Neutral LLM layer: maximum duration of ONE provider call, per catalogue role
# (seconds). The gate must answer fast; a full turn may take longer.
_DEFAULT_LLM_TIMEOUTS = {
    "gate": 8.0,
    "turn": 45.0,
    "summary": 30.0,
    "moderation": 8.0,
    "judge": 20.0,
    "joke_adapt": 20.0,
}


def _llm_timeouts_from_env() -> Dict[str, float]:
    out = dict(_DEFAULT_LLM_TIMEOUTS)
    for role in list(out):
        raw = os.environ.get(f"GATEWAY_LLM_TIMEOUT_{role.upper()}")
        if raw:
            try:
                out[role] = float(raw)
            except ValueError:
                pass
    return out


def _shades_enabled() -> bool:
    """Same parsing as ``config.SHADES_ENABLED`` (the gateway does not import config)."""
    return os.environ.get("SHADES_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


def _hard_limit_from_env() -> int:
    return parse_limit_usd(os.environ.get(HARD_LIMIT_ENV))


@dataclass
class GatewayConfig:
    openai_api_key: Optional[str] = None
    deepl_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    google_vision_api_key: Optional[str] = None
    saucenao_api_key: Optional[str] = None
    tracemoe_api_key: Optional[str] = None  # optional: trace.moe works anonymously
    virustotal_api_key: Optional[str] = None  # /link-check reputation (optional)
    urlscan_api_key: Optional[str] = None     # /link-check scan + screenshot (optional)
    cloudconvert_api_key: Optional[str] = None  # /convert office docs + ebooks; hidden when absent
    blagues_api_token: Optional[str] = None   # Shades jokes (fr); adapter disabled when absent
    jokeapi_enabled: bool = True              # Shades jokes (keyless); JOKEAPI_ENABLED=false turns it off
    deepl_free: bool = True

    # Timeouts (seconds)
    timeout_embed: float = 10.0
    timeout_chat: float = 30.0
    timeout_translate: float = 15.0
    # Transcription uploads a file and processes minutes of audio — it is
    # legitimately slower than a chat completion.
    timeout_transcribe: float = 90.0
    # Image calls upload a few MB and run OCR/vision server-side.
    timeout_vision: float = 30.0
    # Reverse image search: the provider fetches the image and compares it.
    timeout_search: float = 25.0
    # urlscan.io result: the adapter polls inside one call for up to ~40 s.
    timeout_scan: float = 60.0
    # Document conversion (CloudConvert job: import + convert + export, polled).
    timeout_convert: float = 120.0

    # Retry
    max_retries: int = 3
    retry_base_delay: float = 0.5

    # Circuit breaker
    cb_failure_threshold: int = 5
    cb_cooldown: float = 60.0

    # Log buffer (Redis list → PG)
    log_buffer_key: str = "gateway:log_buffer"
    log_flush_batch: int = 50
    log_flush_interval: float = 5.0

    # Provider-account rate limits, per (provider, model). See ratelimit.py.
    model_rate_limits: Dict[Tuple[str, str], List[RateRule]] = field(
        default_factory=_default_model_rate_limits
    )

    # ---- Neutral LLM layer (gateway/llm/, bot.gateway.llm) ----
    llm_timeouts: Dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_LLM_TIMEOUTS))
    # Daily AI budget per server, in micro-dollars (1 USD = 1_000_000). The
    # offer is not decided yet (PLAN §14.4, §19): prudent placeholders.
    llm_budget_free_micros: int = 20_000          # 0.02 USD / server / day
    llm_budget_premium_micros: int = 200_000      # 0.20 USD / server / day
    # Moddy's total AI spend of the day above which tiers drop (0 = off).
    llm_global_budget_micros: int = 20_000_000    # 20 USD / day
    llm_global_soft_pct: int = 80
    llm_hard_cap_pct: int = 150                   # pause tier, % of the server budget
    llm_hysteresis_pct: int = 5
    # Optional second OpenAI-compatible provider (OpenRouter, vLLM, …).
    # The catalogue refers to it by `llm_compat_name`.
    llm_compat_name: Optional[str] = None
    llm_compat_base_url: Optional[str] = None
    llm_compat_api_key: Optional[str] = None
    # Amazon Bedrock (Converse API) under the provider name `bedrock`.
    bedrock_api_key: Optional[str] = None
    bedrock_region: str = "us-east-1"
    bedrock_prompt_cache: bool = True
    bedrock_tail_cache: bool = True
    # Shades guardrails (P2-16, PLAN §8.9): only read when SHADES_ENABLED is on.
    bedrock_guardrail_id: Optional[str] = None
    bedrock_guardrail_version: Optional[str] = None
    bedrock_guardrail_region: str = "eu-west-1"
    azure_content_safety_endpoint: Optional[str] = None
    azure_content_safety_key: Optional[str] = None
    # Hard daily spend limit on paid LLM calls, micro-dollars (gateway/hardlimit.py).
    # 0 = every paid LLM call refused. Never "off".
    llm_hard_limit_micros: int = 20_000_000

    # Cost estimates (USD per 1M tokens)
    cost_table: dict = field(default_factory=lambda: {
        ("openai", "text-embedding-3-small", "input"): 0.02,
        ("openai", "gpt-5.6-luna", "input"): 0.20,
        ("openai", "gpt-5.6-luna", "output"): 1.20,
        ("openai", "gpt-4.1-mini", "input"): 0.40,
        ("openai", "gpt-4.1-mini", "output"): 1.60,
        ("openai", "gpt-4o-mini", "input"): 0.15,
        ("openai", "gpt-4o-mini", "output"): 0.60,
    })

    @classmethod
    def from_env(cls) -> "GatewayConfig":
        return cls(
            openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
            deepl_api_key=os.environ.get("DEEPL_API_KEY") or None,
            groq_api_key=os.environ.get("GROQ_API_KEY") or None,
            google_vision_api_key=os.environ.get("GOOGLE_VISION_API_KEY") or None,
            saucenao_api_key=os.environ.get("SAUCENAO_API_KEY") or None,
            tracemoe_api_key=os.environ.get("TRACEMOE_API_KEY") or None,
            virustotal_api_key=os.environ.get("VIRUSTOTAL_API_KEY") or None,
            urlscan_api_key=os.environ.get("URLSCAN_API_KEY") or None,
            cloudconvert_api_key=os.environ.get("CLOUDCONVERT_API_KEY") or None,
            # Joke sources exist only for Shades: off (no session, no log line)
            # unless SHADES_ENABLED is on.
            blagues_api_token=(os.environ.get("BLAGUES_API_TOKEN") or None)
            if _shades_enabled() else None,
            jokeapi_enabled=_shades_enabled()
            and os.environ.get("JOKEAPI_ENABLED", "true").lower() != "false",
            deepl_free=os.environ.get("DEEPL_FREE", "true").lower() != "false",
            timeout_embed=float(os.environ.get("GATEWAY_TIMEOUT_EMBED", "10")),
            timeout_chat=float(os.environ.get("GATEWAY_TIMEOUT_CHAT", "30")),
            timeout_translate=float(os.environ.get("GATEWAY_TIMEOUT_TRANSLATE", "15")),
            timeout_transcribe=float(os.environ.get("GATEWAY_TIMEOUT_TRANSCRIBE", "90")),
            timeout_vision=float(os.environ.get("GATEWAY_TIMEOUT_VISION", "30")),
            timeout_search=float(os.environ.get("GATEWAY_TIMEOUT_SEARCH", "25")),
            timeout_scan=float(os.environ.get("GATEWAY_TIMEOUT_SCAN", "60")),
            timeout_convert=float(os.environ.get("GATEWAY_TIMEOUT_CONVERT", "120")),
            max_retries=int(os.environ.get("GATEWAY_MAX_RETRIES", "3")),
            retry_base_delay=float(os.environ.get("GATEWAY_RETRY_BASE_DELAY", "0.5")),
            cb_failure_threshold=int(os.environ.get("GATEWAY_CB_FAILURE_THRESHOLD", "5")),
            cb_cooldown=float(os.environ.get("GATEWAY_CB_COOLDOWN", "60")),
            llm_timeouts=_llm_timeouts_from_env(),
            llm_budget_free_micros=_int_env("SHADES_BUDGET_FREE_MICROS", 20_000),
            llm_budget_premium_micros=_int_env("SHADES_BUDGET_PREMIUM_MICROS", 200_000),
            llm_global_budget_micros=_int_env("SHADES_BUDGET_GLOBAL_MICROS", 20_000_000),
            llm_global_soft_pct=_int_env("SHADES_BUDGET_GLOBAL_SOFT_PCT", 80),
            llm_hard_cap_pct=_int_env("SHADES_BUDGET_HARD_CAP_PCT", 150),
            llm_hysteresis_pct=_int_env("SHADES_BUDGET_HYSTERESIS_PCT", 5),
            llm_compat_name=os.environ.get("LLM_COMPAT_NAME") or None,
            llm_compat_base_url=os.environ.get("LLM_COMPAT_BASE_URL") or None,
            llm_compat_api_key=os.environ.get("LLM_COMPAT_API_KEY") or None,
            bedrock_api_key=(os.environ.get("BEDROCK_API_KEY")
                             or os.environ.get("AWS_BEARER_TOKEN_BEDROCK") or None),
            bedrock_region=os.environ.get("BEDROCK_REGION") or "us-east-1",
            bedrock_prompt_cache=os.environ.get("BEDROCK_PROMPT_CACHE", "true").lower() != "false",
            bedrock_tail_cache=os.environ.get("BEDROCK_TAIL_CACHE", "true").lower()
            not in ("0", "false", "no", "off"),
            llm_hard_limit_micros=_hard_limit_from_env(),
            bedrock_guardrail_id=(os.environ.get("BEDROCK_GUARDRAIL_ID") or None)
            if _shades_enabled() else None,
            bedrock_guardrail_version=os.environ.get("BEDROCK_GUARDRAIL_VERSION") or None,
            bedrock_guardrail_region=os.environ.get("BEDROCK_GUARDRAIL_REGION") or "eu-west-1",
            azure_content_safety_endpoint=(os.environ.get("AZURE_CONTENT_SAFETY_ENDPOINT")
                                           or None) if _shades_enabled() else None,
            azure_content_safety_key=os.environ.get("AZURE_CONTENT_SAFETY_KEY") or None,
        )
