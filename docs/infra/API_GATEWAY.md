# Moddy — API Gateway

> **Read this before writing any code that calls OpenAI, DeepL, Groq, or any future external API.**
> No module calls provider APIs directly. Everything goes through `bot.gateway`.

---

## Overview

The `gateway/` package is a centralized, in-process API library shared by the Discord bot.
It enforces a single execution pipeline for every outbound API call:

```
quota check → rate-limit reservation → resilience (timeout / retry / circuit breaker)
    → provider call → quota consume + rate-limit reconciliation → log
```

This guarantees:
- **Every call is logged** — both to the staff webhook (`api_call` category) and to the `api_calls` PG table.
- **Quotas are enforced** before any provider is contacted.
- **Our provider-account limits are never breached** (requests/minute, audio-seconds/hour, …).
- **Failures are typed** — consumers never see raw provider exceptions.
- **One source of truth** for all external API state (circuit breakers, quota counters in Redis).

---

## Quick Start

```python
# From any cog or module — never import openai or aiohttp for API calls
from gateway import QuotaTarget

# AI chat (quota-gated per guild)
result = await bot.gateway.ai.chat(
    system="You are a helpful assistant.",
    user="Summarize the following text: ...",
    model="gpt-5.6-luna",
    temperature=0.3,
    max_tokens=150,
    quota=[QuotaTarget.guild(guild.id, "ban_reason")],
    call_type="ban_reason",
    metadata={"guild_id": guild.id, "user_id": user.id},
)
# result: str (or dict if json_mode=True)
# Reasoning models (gpt-5*, gpt-6*, o-series): the OpenAI adapter maps
# max_tokens → max_completion_tokens, drops temperature (only the default is
# accepted) and sends reasoning_effort="none" unless the payload sets one.

# AI embed (not quota-gated)
vectors = await bot.gateway.ai.embed(
    ["text one", "text two"],
    call_type="embed",
    metadata={"guild_id": guild.id},
)
# vectors: list[list[float]], order preserved

# Translation
out = await bot.gateway.translation.translate(
    text,
    target_lang="EN-US",
    quota=[QuotaTarget.user(user.id, "translation")],
    call_type="translation",
    metadata={"user_id": user.id},
)
# out: {"text": "...", "detected_source_language": "FR"}

# Speech-to-text (Groq Whisper) — `duration_hint` is what the audio-seconds
# rate limit reserves; the exact duration reported by the model reconciles it.
result = await bot.gateway.transcription.transcribe(
    audio_bytes,
    filename="voice-message.ogg",
    content_type="audio/ogg",
    duration_hint=12.4,
    quota=[QuotaTarget.user(user.id, "voice_transcription")],
    call_type="voice_transcription",
    metadata={"guild_id": guild.id, "user_id": user.id},
)
# result: Transcription(text=..., language=..., duration=...)

# Vision on one image (OpenAI) — the bytes ride on CallSpec.binary; the adapter
# builds the image_url part at send time, so logs never carry base64.
text = await bot.gateway.ai.vision(
    image=jpeg_bytes, mime="image/jpeg",
    system="You are an OCR engine…", prompt="Transcribe the text of this image.",
    model="gpt-5.6-luna", detail="high", max_tokens=700,
    quota=[QuotaTarget.guild(guild.id, "automod_image_ocr")],
    call_type="automod_image_ocr",
)

# Google Cloud Vision — SafeSearch and document OCR (monthly free tier, see
# "Provider Rate Limits": calendar-month, fail-closed rules).
verdict = await bot.gateway.vision.safe_search(
    jpeg_bytes, mime="image/jpeg",
    quota=[QuotaTarget.guild(guild.id, "automod_safesearch")],
    call_type="automod_safesearch",
)
# verdict: SafeSearchResult(adult="VERY_LIKELY", racy=..., violence=..., medical=..., spoof=...)
ocr = await bot.gateway.vision.document_text(
    image_bytes, mime="image/png",
    quota=[QuotaTarget.user(user.id, "ocr_command")], call_type="ocr_command",
)
# ocr: OcrResult(text=..., language=...)

# Availability check (for graceful degradation)
available = await bot.gateway.quota_available(QuotaTarget.guild(guild.id, "ban_reason"))
```

---

## Architecture

```
gateway/
├── __init__.py          # Gateway class (bot.gateway)
├── config.py            # GatewayConfig (from env vars)
├── errors.py            # Typed error hierarchy
├── spec.py              # CallSpec, QuotaTarget, QuotaScope
├── quota.py             # QuotaManager (Redis counters + PG limits)
├── ratelimit.py         # RateLimiter (provider-account windows, weighted units)
├── resilience.py        # CircuitBreaker + retry/backoff
├── logger.py            # GatewayLogger (Redis buffer → PG + webhook)
├── executor.py          # GatewayExecutor (single execution path)
├── adapters/
│   ├── base.py          # AbstractAdapter + AdapterResult
│   ├── openai.py        # OpenAIAdapter (embed + chat)
│   ├── deepl.py         # DeepLAdapter (translate)
│   └── groq.py          # GroqAdapter (transcribe)
└── clients/
    ├── ai.py            # AIClient (gw.ai.embed, gw.ai.chat)
    ├── translation.py   # TranslationClient (gw.translation.translate)
    └── transcription.py # TranscriptionClient (gw.transcription.transcribe)
```

The `Gateway` is instantiated in `bot.__init__` and started in `setup_hook` after Redis and the DB pool are ready.

---

## Quota System

### How it works

Quotas use **daily Redis counters** that auto-reset via UTC date-keyed keys (no cron job needed).

```
quota:{scope}:{key}:{type}:{YYYYMMDD}  →  integer counter
```

Key TTL is 48 hours; yesterday's key expires automatically.

### Quota scopes

| Scope | Example target | Use case |
|-------|---------------|----------|
| `guild` | `QuotaTarget.guild(guild_id, "ban_reason")` | Protect per-server AI budget |
| `user` | `QuotaTarget.user(user_id, "translation")` | Per-user translation cap |
| `global` | `QuotaTarget.global_("ban_reason")` | Platform-wide safety net |
| `custom` | `QuotaTarget.custom("campaign-X", "chatbot")` | Arbitrary bucket |

### Multi-target plans

A single call can debit multiple targets (e.g. guild + user). **All** must pass the check before the call is made. **All** are consumed on success. A failed call consumes nothing.

### DB tables

```sql
quota_limits    -- default limits per (scope, type, tier)
quota_overrides -- per-entity overrides (a VIP guild, a specific user)
```

Limits are cached in memory with a 60-second TTL to avoid PG hits on the hot path.

### Current limits (all unlimited — tighten via quota_overrides)

| call_type | scope | daily_limit |
|-----------|-------|-------------|
| `ban_reason` | guild | -1 (unlimited) |
| `ban_reason` | global | -1 |
| `translation` | user | -1 |
| `translation` | global | -1 |
| `chatbot` | guild | -1 |
| `voice_transcription` | user / guild / global | -1 |
| `automod_safesearch` | guild / global | -1 (the binding cap is the monthly Vision rule + the automod pacing) |
| `automod_profile_safesearch` | guild / global | -1 (member avatars / banners; binding cap = the `safe_search_profile` monthly rule + the automod pacing and `PROFILE_GUILD_DAILY_SHARE`) |
| `automod_image_ocr` | guild | **300** |
| `automod_image_ocr` | global | -1 |
| `ocr_command` | user | **10** |
| `ocr_command` | guild | **100** |
| `ocr_command` | global | -1 |
| `tldr` | user / guild | **10** / **100** |
| `link_check` | user / guild | **10** / **100** |
| `sauce` | user / guild | **15** / **150** |
| `convert_cloud` | user / guild | **5** / **30** |
| `tldr` / `link_check` / `sauce` / `convert_cloud` | global | -1 |

To add a limit for a specific guild:
```sql
INSERT INTO quota_overrides (scope, key, type, daily_limit)
VALUES ('guild', '123456789', 'ban_reason', 100)
ON CONFLICT (scope, key, type) DO UPDATE SET daily_limit = EXCLUDED.daily_limit;
```

---

## Call Types

| `call_type` | Provider/op | Quota target(s) | Gated? |
|-------------|-------------|-----------------|:------:|
| `ban_reason` | openai/chat | guild | ✅ |
| `embed` | openai/embed | — | ❌ |
| `translation` | deepl/translate | user | ✅ |
| `chatbot` | openai/chat | guild + user | ✅ |
| `automod_embed` | openai/embed | — | ❌ |
| `automod_decision` | openai/chat | guild | ✅ |
| `automod_rules_check` | openai/chat | guild | ✅ |
| `text_fix` | openai/chat (`gpt-5.6-luna`) | user + guild | ✅ |
| `text_rephrase` | openai/chat (`gpt-4.1-mini`) | user + guild | ✅ |
| `text_summarize` | openai/chat (`gpt-4.1-mini`) | user + guild | ✅ |

| `voice_transcription` | groq/transcribe (`whisper-large-v3-turbo`) | user + guild | ✅ |
| `automod_image_ocr` | openai/vision (`gpt-5.6-luna`) | guild + global | ✅ |
| `automod_safesearch` | google_vision/safe_search | guild + global | ✅ |
| `automod_profile_safesearch` | google_vision/safe_search (accounted on `safe_search_profile`) | guild + global | ✅ |
| `ocr_command` | google_vision/document_text | user + guild + global | ✅ |
| `tldr` | openai/chat (`gpt-4.1-mini`) | user + guild | ✅ |
| `link_check` | virustotal/`url_report`·`url_submit`·`analysis` + urlscan/`scan_submit`·`scan_result` | user + guild (charged once, on the first provider call) | ✅ |
| `sauce` | saucenao/search + tracemoe/search | user + guild (charged once) | ✅ |
| `convert_cloud` | cloudconvert/convert | user + guild | ✅ |
| `translation` (source `translate_button`) | deepl/translate | user (the person who clicks) | ✅ |
| `ai_detector_command` | openai/content_provenance (accounted on `content_provenance`) | — (rate limits only) | ❌ |
| `ai_detector_auto` | openai/content_provenance (accounted on `content_provenance_auto`) | — (rate limits only) | ❌ |

> `text_*` calls come from `cogs/text_tools.py` (`/fix`, `/rephrase`, `/summarize`).
> The guild target is only added when the command runs inside a server — in DMs
> and user-installed contexts only the user bucket is debited.
>
> `automod_image_ocr` / `automod_safesearch` / `automod_profile_safesearch` come
> from `services/automod_image_service.py` (automod image features, see
> [AUTOMOD.md](../features/AUTOMOD.md) §4.2/§4.3; the profile variant is called by
> `services/automod_profile_service.py`, §4.4); `ocr_command` from
> `services/ocr_service.py` (see [OCR.md](../features/OCR.md)).
>
> `voice_transcription` comes from `services/transcription_service.py`
> (see [VOICE_TRANSCRIPTION.md](../features/VOICE_TRANSCRIPTION.md)). Same rule for the
> guild target; it is additionally capped by the provider rate limits below.
>
> Utility tools ([TOOLS.md](../features/TOOLS.md)): `tldr` from `cogs/tools_text.py`;
> `link_check` from `services/web_tools_service.py` via `bot.gateway.virustotal` /
> `bot.gateway.urlscan` (`gateway/clients/web_security.py`) — the checked URL
> travels in `CallSpec.binary`, only its host is logged; `sauce` from
> `services/sauce_service.py` via `gateway/clients/image_search.py`;
> `convert_cloud` from `services/media_tools_service.py` via
> `bot.gateway.cloudconvert` (`gateway/clients/conversion.py`) — the Discord CDN
> import URL goes in `metadata`, never in `payload`, and export links must be on
> `*.cloudconvert.com`. Every one of these providers is optional: without its key
> the adapter is not started and the feature degrades (local checks only for
> `/link-check`, "unavailable" for `/sauce`, office/ebook formats hidden in
> `/convert`).
>
> `ai_detector_*` come from `services/ai_detector_service.py` via
> `bot.gateway.provenance` (`gateway/clients/provenance.py`): OpenAI's
> `POST /v1/content_provenance_checks` (C2PA + SynthID), multipart, image on
> `CallSpec.binary`. A `400` (file refused) is returned as `{"rejected": true}`
> data, not raised, so odd files never trip the circuit breaker. See
> [AI_DETECTOR.md](../features/AI_DETECTOR.md) §9.
>
> **Not through the gateway:** keyless public APIs (Wiktionary, HIBP range,
> RDAP, DNS-over-HTTPS, crt.sh, Statuspage, Annuaire des Entreprises, Deezer,
> iTunes Search, Spotify pages, WhatsMyName sites) go through `bot.public_api`
> (`services/public_api.py`). Documented exception: `/username` makes ~650
> requests per search, which would flood the gateway's per-call logging.

---

## Provider Rate Limits

Quotas answer "may this *guild/user* spend one more call today?".
`gateway/ratelimit.py` answers a different question: **"would this call breach
the limit our provider account is capped at?"** — global, per `(provider, model)`,
several windows at once, metered in arbitrary units.

Rules live in `gateway/config.py` and mirror the provider console:

| Provider / model | Rule | Limit | Window | Env override |
|---|---|---|---|---|
| groq / `whisper-large-v3-turbo` | `rpm` | 20 requests | 1 min | `GROQ_WHISPER_RPM` |
| | `rpd` | 2 000 requests | 1 day | `GROQ_WHISPER_RPD` |
| | `ash` | 7 200 audio seconds | 1 hour | `GROQ_WHISPER_AUDIO_SECONDS_PER_HOUR` |
| | `asd` | 28 800 audio seconds | 1 day | `GROQ_WHISPER_AUDIO_SECONDS_PER_DAY` |
| openai / `text-embedding-3-small` | `rpm` | 3 000 requests | 1 min | `OPENAI_EMBED_RPM` |
| openai / `gpt-5.6-luna` | `rpm` | 500 requests | 1 min | `OPENAI_NANO_RPM` |
| openai / `gpt-4.1-mini` | `rpm` | 500 requests | 1 min | `OPENAI_MINI_RPM` |
| openai / `content_provenance` (on demand) | `rpm` / `rpd` | 10 / 500 requests | 1 min / 1 day | `OPENAI_PROVENANCE_RPM` / `_RPD` |
| openai / `content_provenance_auto` (module) | `rpm` / `rpd` | 10 / 1 000 requests | 1 min / 1 day | `OPENAI_PROVENANCE_AUTO_RPM` / `_RPD` |
| google_vision / `safe_search` | `rpmo` | 1 000 requests | **calendar month** (Pacific), fail-closed | `GOOGLE_VISION_SAFESEARCH_MONTHLY` |
| google_vision / `safe_search_profile` | `rpmo` | 1 000 requests | **calendar month** (Pacific), fail-closed — a separate budget for member avatars / banners (same SafeSearch API call, own accounting key) | `GOOGLE_VISION_SAFESEARCH_PROFILE_MONTHLY` |
| google_vision / `document_text` | `rpmo` | 1 000 requests | **calendar month** (Pacific), fail-closed | `GOOGLE_VISION_OCR_MONTHLY` |
| saucenao / `search` | `r30s` | 6 requests | 30 s | `SAUCENAO_PER_30S` |
| | `rpd` | 100 requests | 1 day | `SAUCENAO_PER_DAY` |
| tracemoe / `search` | `rpmo` | 100 (1 000 with a key) | calendar month (UTC) | `TRACEMOE_MONTHLY` |
| | `rpm` | 30 requests | 1 min | `TRACEMOE_PER_MINUTE` |
| virustotal / `public_api` (all three operations) | `rpm` | 4 requests | 1 min | `VIRUSTOTAL_PER_MINUTE` |
| | `rpd` | 500 requests | 1 day | `VIRUSTOTAL_PER_DAY` |
| urlscan / `scan` | `rpm` / `rpd` | 10 / 400 | 1 min / 1 day | `URLSCAN_SCAN_PER_MINUTE` / `URLSCAN_SCAN_PER_DAY` |
| urlscan / `result` | `rpm` / `rpd` | 60 / 4 000 | 1 min / 1 day | `URLSCAN_RESULT_PER_MINUTE` / `URLSCAN_RESULT_PER_DAY` |
| cloudconvert / `convert` | `rpm` | 10 requests | 1 min | `CLOUDCONVERT_PER_MINUTE` |
| | `rpd` | 25 requests (free allowance), **fail-closed** | 1 day | `CLOUDCONVERT_PER_DAY` |

> **VirusTotal's free (public) API forbids commercial use.** Moddy has a paid
> Premium: keep `VIRUSTOTAL_API_KEY` unset, or buy a commercial licence, before
> enabling it in production. At 4 requests a minute the whole bot gets roughly
> one fresh analysis a minute; `/link-check` then says "busy" and keeps its local
> checks.

The OpenAI values mirror our org's Tier 1 limits (platform.openai.com → Limits
→ Rate limits). Only RPM is enforced (not TPM) — estimating tokens ahead of
the call would need a tokenizer, and RPM alone stops the bot from bursting
past what the account tier allows. Raise them (env vars above) when the
account tier changes.

How it works:
- Fixed windows in Redis (`ratelimit:{provider}:{model}:{rule}:{window}`), shared across shards.
- A call **reserves** its cost before the provider is contacted (atomic `INCRBYFLOAT`,
  rolled back if it breached) — concurrent calls cannot collectively overshoot.
- The reservation is **released** when the call fails, and **reconciled** when the
  provider reports the real cost (audio duration is estimated before, measured after).
- Redis unavailable ⇒ **fail open**. A limiter that cannot count must never take a feature down.
  **Exception:** a rule flagged `fail_closed=True` refuses the call instead — used for
  the Google Vision free tier, where every unit past the allowance is billed.
- `RateRule(calendar="month")` follows the calendar month in `tz` (default
  `America/Los_Angeles`, Google's billing clock): the window index is `YYYYMM`, so the
  counter resets exactly when the provider's free tier does. Google Vision has no
  "model": its rules are keyed on the billed feature (`safe_search`, `document_text`),
  which the `VisionClient` passes as `CallSpec.model`. `VisionClient.safe_search(budget_model=...)`
overrides that key: member-profile checks pass `MODEL_SAFE_SEARCH_PROFILE`
(`safe_search_profile`), which selects a **separate** monthly rule while the
adapter still calls the real SafeSearch operation. Google's free tier is 1000
units/month per account, so the two SafeSearch budgets together (default 1000 +
1000) can exceed it — lower one env var if that matters.

Breaching one raises `ModelRateLimitError` (`.rule`, `.limit`, `.retry_after`)
**without contacting the provider**.

### Adding limits for a new model
```python
# gateway/config.py
def _default_model_rate_limits():
    return {
        ("groq", "whisper-large-v3-turbo"): _whisper_turbo_rules(),
        ("myprovider", "my-model"): [RateRule("rpm", UNIT_REQUESTS, MINUTE, 100)],
    }
```

---

## Resilience

### Timeouts
- `embed`: 10s
- `chat`: 30s
- `translate`: 15s
- `transcribe`: 90s (uploads a file and processes minutes of audio)

Override via env vars: `GATEWAY_TIMEOUT_EMBED`, `GATEWAY_TIMEOUT_CHAT`,
`GATEWAY_TIMEOUT_TRANSLATE`, `GATEWAY_TIMEOUT_TRANSCRIBE`.

### Retry + backoff
- 3 retries by default (configurable via `GATEWAY_MAX_RETRIES`)
- Exponential backoff: `base * 2^n + jitter`
- Retries on: 429, 5xx, timeouts, connection errors
- No retry on 4xx (except 429) — bad request won't fix itself

### Circuit breaker
- Opens after 5 consecutive failures (`GATEWAY_CB_FAILURE_THRESHOLD`)
- Stays open for 60s (`GATEWAY_CB_COOLDOWN`)
- Half-open probe on next call after cooldown
- In-memory per `(provider, operation)` pair

---

## Logging

### Staff webhook (`api_call` category)
Every call fires `bot.tech_logger.log_api_call(entry, request_payload=…, response_data=…)` — this uses the standard `TechLogger._card / _dispatch` pipeline, routing to the `LOG_WEBHOOK_API_CALL` webhook (falls back to `LOG_WEBHOOK_DEFAULT`).

The webhook message **attaches two text files**: `prompt_<cid>.txt` (the request that was sent — chat messages are rendered as `===== SYSTEM/USER =====` sections; other payloads as pretty JSON) and `response_<cid>.txt` (the raw response; bulky embedding vectors are summarized, not dumped). Files are capped at 200k chars and referenced by Components V2 `File` items on the card. The prompt/response are forwarded to the webhook **only** — they are not persisted in the Redis buffer or the `api_calls` PG table.

### PG table (`api_calls`)
All calls are buffered in a Redis list (`gateway:log_buffer`) and flushed to the `api_calls` PG table every 5 seconds by a background task. The hot path never touches PG directly.

Fields logged: `correlation_id`, `call_type`, `provider`, `operation`, `model`, `guild_id`, `user_id`, `quota_targets`, `tokens_prompt`, `tokens_completion`, `tokens_total`, `latency_ms`, `attempts`, `success`, `error_type`, `estimated_cost`.

### correlation_id
Pass the same `correlation_id` across multiple gateway calls that belong to the same user interaction. This links `embed` + `chat` calls in `api_calls` for the same moderation decision.

---

## Error Types

Consumers catch `GatewayError` or its subclasses — never raw provider exceptions.

```python
from gateway import (
    GatewayError,         # base — catch-all
    QuotaExceededError,   # .target: QuotaTarget that was exceeded
    RateLimitError,       # .provider, .retry_after — provider-side 429
    ModelRateLimitError,  # .rule, .limit, .retry_after — OUR limit, call not made
    APIUnavailableError,  # .provider — circuit open or retries exhausted
    GatewayTimeoutError,  # call timed out
    ProviderError,        # .provider, .status, .body — unrecoverable HTTP error
    ConfigurationError,   # missing API key, unknown operation
)
```

### Recommended consumer behavior

```python
from gateway import QuotaExceededError, APIUnavailableError

try:
    result = await bot.gateway.ai.chat(...)
except QuotaExceededError:
    # Graceful degradation: skip AI, fall back to regex/manual
    return None
except (APIUnavailableError, GatewayError):
    # Provider down: skip, requeue if needed
    return None
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENAI_API_KEY` | — | Required for AI features |
| `DEEPL_API_KEY` | — | Required for translation |
| `GROQ_API_KEY` | — | Required for voice transcription |
| `GOOGLE_VISION_API_KEY` | — | Google Cloud Vision API key (SafeSearch for automod images, document OCR for `/ocr`). The Cloud project needs the Vision API enabled and a billing account, even inside the free tier |
| `GOOGLE_VISION_SAFESEARCH_MONTHLY` | `1000` | SafeSearch units per calendar month (fail-closed) |
| `GOOGLE_VISION_SAFESEARCH_PROFILE_MONTHLY` | `1000` | SafeSearch units per calendar month for member profiles (avatars / banners), accounted apart from message images (fail-closed) |
| `GOOGLE_VISION_OCR_MONTHLY` | `1000` | Document OCR units per calendar month (fail-closed) |
| `GATEWAY_TIMEOUT_VISION` | `30` | Timeout of vision / SafeSearch / OCR calls (seconds) |
| `DEEPL_FREE` | `true` | Use free-tier DeepL endpoint |
| `GATEWAY_TIMEOUT_EMBED` | `10` | Embed timeout (seconds) |
| `GATEWAY_TIMEOUT_CHAT` | `30` | Chat timeout (seconds) |
| `GATEWAY_TIMEOUT_TRANSLATE` | `15` | Translate timeout (seconds) |
| `GATEWAY_TIMEOUT_TRANSCRIBE` | `90` | Transcribe timeout (seconds) |
| `GROQ_WHISPER_RPM` | `20` | Whisper requests per minute (provider account) |
| `GROQ_WHISPER_RPD` | `2000` | Whisper requests per day |
| `GROQ_WHISPER_AUDIO_SECONDS_PER_HOUR` | `7200` | Whisper audio seconds per hour |
| `GROQ_WHISPER_AUDIO_SECONDS_PER_DAY` | `28800` | Whisper audio seconds per day |
| `OPENAI_EMBED_RPM` | `3000` | `text-embedding-3-small` requests per minute (provider account) |
| `OPENAI_NANO_RPM` | `500` | `gpt-5.6-luna` requests per minute |
| `OPENAI_MINI_RPM` | `500` | `gpt-4.1-mini` requests per minute |
| `OPENAI_PROVENANCE_RPM` / `OPENAI_PROVENANCE_RPD` | `10` / `500` | OpenAI provenance checks on demand (`/ai-check`, details button). OpenAI publishes no number ("strict"): copy the org's *Limits* page |
| `OPENAI_PROVENANCE_AUTO_RPM` / `OPENAI_PROVENANCE_AUTO_RPD` | `10` / `1000` | OpenAI provenance checks from the module (opt-in servers). Keep both sums under the real limit |
| `GATEWAY_MAX_RETRIES` | `3` | Max retry attempts |
| `GATEWAY_RETRY_BASE_DELAY` | `0.5` | Retry base delay (seconds) |
| `GATEWAY_CB_FAILURE_THRESHOLD` | `5` | Circuit breaker failure count |
| `GATEWAY_CB_COOLDOWN` | `60` | Circuit breaker cooldown (seconds) |
| `LOG_WEBHOOK_API_CALL` | — | Webhook for API call logs (falls back to `LOG_WEBHOOK_DEFAULT`) |
| `SAUCENAO_API_KEY` | — | `/sauce` (SauceNAO). Absent → SauceNAO disabled |
| `TRACEMOE_API_KEY` | — | `/sauce` anime search (optional: anonymous = 100 searches a month per IP) |
| `VIRUSTOTAL_API_KEY` | — | `/link-check` reputation (optional). **Free tier forbids commercial use** |
| `URLSCAN_API_KEY` | — | `/link-check` sandboxed scan + screenshot (optional) |
| `CLOUDCONVERT_API_KEY` | — | `/convert` office documents and ebooks (optional; formats hidden without it) |
| `CLOUDCONVERT_SANDBOX` | `false` | Use CloudConvert's sandbox API (testing) |
| `GATEWAY_TIMEOUT_SEARCH` | `25` | SauceNAO / trace.moe / VirusTotal / urlscan submit timeout (seconds) |
| `GATEWAY_TIMEOUT_SCAN` | `60` | urlscan result (the adapter polls up to ~40 s inside one call) |
| `GATEWAY_TIMEOUT_CONVERT` | `120` | CloudConvert job (import + convert + export, polled) |
| `GATEWAY_LLM_TIMEOUT_<ROLE>` | gate `8`, turn `45`, summary `30`, moderation `8`, judge `20` | Neutral LLM layer: max duration of one provider call, per catalogue role (seconds) |
| `SHADES_BUDGET_FREE_MICROS` | `20000` | Daily AI budget of a free server, micro-dollars (0.02 USD). Placeholder: the offer is not decided |
| `SHADES_BUDGET_PREMIUM_MICROS` | `200000` | Daily AI budget of a premium server, micro-dollars (0.20 USD). Placeholder |
| `SHADES_BUDGET_GLOBAL_MICROS` | `20000000` | Moddy's total AI spend of the day above which every server drops a tier (20 USD; `0` = off) |
| `SHADES_BUDGET_GLOBAL_SOFT_PCT` | `80` | % of the global budget at which **free** servers drop a tier |
| `SHADES_BUDGET_HARD_CAP_PCT` | `150` | % of a server's budget at which it reaches tier 5 (pause) |
| `SHADES_BUDGET_HYSTERESIS_PCT` | `5` | Points under a threshold before a server climbs back to a better tier |
| `LLM_COMPAT_NAME` / `LLM_COMPAT_BASE_URL` / `LLM_COMPAT_API_KEY` | — | Optional second OpenAI-compatible provider (OpenRouter, vLLM, Ollama…), referred to by `LLM_COMPAT_NAME` in the LLM catalogue |
| `LLM_HARD_LIMIT_USD_PER_DAY` | `20` | **Hard** daily spend limit on paid LLM calls (USD, UTC day, every process). Past it every `llm_complete` is refused. `0` or an invalid value refuses everything; there is no "off". See § Hard spend limit |
| `BEDROCK_API_KEY` (or `AWS_BEARER_TOKEN_BEDROCK`) | — | Amazon Bedrock API key: enables the `bedrock` LLM provider (Converse API, bearer token) |
| `BEDROCK_REGION` | `us-east-1` | Bedrock Runtime region (`bedrock-runtime.<region>.amazonaws.com`) |
| `BEDROCK_PROMPT_CACHE` | `true` | Sends a `cachePoint` after the stable system prefix when the request has a `cache_hint`. Set `false` for a model without prompt caching if Bedrock refuses it |
| `BEDROCK_TAIL_CACHE` | `true` | With tools and a `cache_hint`, a second `cachePoint` at the end of the messages: the next call of a tool loop (or a regeneration) reads the whole previous request from the cache. `0` / `false` turns only this one off |
| `OPENAI_MODERATION_RPM` / `OPENAI_MODERATION_RPD` | `100` / `20000` | `omni-moderation-latest` local caps (price and real limits **not verified**) |

---

## Neutral LLM layer (`bot.gateway.llm`)

> Built for **Shades** (docs/features/shades/PLAN.md §5.3, §5.4). Existing AI
> features (text tools, automod, OCR, AI detector…) keep `bot.gateway.ai`
> (`AIClient`) unchanged.

The caller asks for a **role**, never a model. The gateway picks the provider
and model from a catalogue, according to the server's **usage tier**, runs the
call through the usual executor (quota, provider rate limit, retries, circuit
breaker, logs), computes its exact cost and adds it to the server's daily
budget.

```python
from gateway.llm import LLMRequest, LLMMessage, ToolSpec

resp = await bot.gateway.llm.complete(LLMRequest(
    role="turn",                       # gate | turn | summary | judge | memory_extract | gate_initiative
    messages=[LLMMessage(role="system", content=prefix),
              LLMMessage(role="user", content=text)],
    tools=[ToolSpec(name="react", description="…", parameters={...})],  # JSON Schema
    response_format="text",            # or "json" (+ json_schema)
    max_output_tokens=400,             # capped by the catalogue entry
    cache_hint="shade:moddy:v1",       # stable prefix id (OpenAI prompt_cache_key)
    guild_id=guild.id, user_id=member.id,
    correlation_id=turn_id,            # generated if absent
    feature="shades",
))
resp.text, resp.tool_calls            # ToolCall(id, name, arguments: dict, invalid, error)
resp.usage                            # input / output / cached_input tokens
resp.cost_micros, resp.tier, resp.provider, resp.model, resp.catalog_version
resp.finish_reason                    # stop | length | tool_calls | content_filter | error

verdict = await bot.gateway.llm.moderate(text, guild_id=guild.id, correlation_id=turn_id)
verdict.flagged, verdict.categories   # category -> score

state = await bot.gateway.llm.tier_state(guild.id)   # /config, /dev shades inspect
state.tier, state.spent_micros, state.budget_micros, state.global_pressure

bot.gateway.llm_available()           # valid catalogue + one of its providers configured
```

### Files

| File | Role |
|---|---|
| `gateway/llm/types.py` | `LLMRequest`, `LLMMessage`, `ToolSpec`, `ToolCall`, `Usage`, `LLMResponse`, `ModerationVerdict`, `LLMCallRecord` (Pydantic 2, pure) |
| `gateway/llm/catalog.json` | The catalogue shipped with the code |
| `gateway/llm/catalog.py` | Strict validation, `resolve(role, tier)`, `estimate_cost`, `CatalogStore` (Redis override) |
| `gateway/llm/tiers.py` | `compute_tier` (pure, hysteresis), global pressure, `BudgetTracker` (Redis) |
| `gateway/llm/openai_wire.py` | Chat Completions / moderations wire format ⇄ neutral types (pure) |
| `gateway/adapters/openai_compat.py` | `llm_complete` / `llm_moderate` operations (mixin) + `OpenAICompatAdapter` |
| `gateway/clients/llm.py` | `LLMClient` = `bot.gateway.llm` |

### Catalogue

`(role, tier) → {provider, model, price_in_per_mtok, price_out_per_mtok,
price_cached_in_per_mtok, context_window, max_output_tokens, supports:{tools,
json, vision}, fallback: {provider, model} | null, unverified, reasoning?}`. Prices are USD
per million tokens in the JSON and become integer **micro-dollars** at load;
every cost is an integer number of micro-dollars, rounded up. `"*"` gives one
entry for every tier.

Optional `reasoning: {mode, effort?, headroom_tokens}` (`catalog.Reasoning`):
`mode` = `default` (the adapter's per-model rules decide), `adaptive` (the
model thinks in a separate block that is never part of the text) or `off`;
`effort` = `low` / `medium` / `high` (sent as `output_config.effort`, not yet
seen working on Bedrock: leave it out unless tested); `headroom_tokens` (0 to
16000) is added to the call's output cap, because thinking tokens count
against it — the hard spend limit reserves on the raised cap. The `turn`
entries use `{"mode": "adaptive", "headroom_tokens": 2000}`: with Haiku 5.5's
thinking off, the model wrote its reasoning into the answer members read
(2026-12-11). A Redis catalogue override can switch it back to `off` without
a deploy.

- **Validation** at load: unknown role, missing tier, missing field, negative
  price, wrong schema → `CatalogError`. An invalid shipped file disables
  `bot.gateway.llm` (error logged); a test keeps the file valid.
- **`memory_extract`** (Shades P2-06): one grouped JSON call per conversation
  that fell asleep, small model, 400 output tokens at most
  (`shades/memory/extract.py`). The memory embeddings do not go through the
  LLM layer: `bot.gateway.ai.embed(model="text-embedding-3-small",
  call_type="shades.memory_embed")`, cached 1 h in Redis by text fingerprint.
- **`gate_initiative`** (Shades P2-10): the initiative evaluation (hidden
  thought + motivation score 1-5 + kind, JSON, 160 output tokens), small
  model, `user_id=None`. Its calls are bounded by the evaluation cooldowns
  of `shades/initiative.py`; the initiatives themselves by the daily budget
  `QuotaTarget.guild(gid, "shades_initiative")` (a `quota_overrides` /
  `quota_limits` row can only lower the intensity's cap).
- **Safety roles** (`moderation`, `judge`) must use the same model at every
  tier — a catalogue that degrades them is refused. They also skip the tier
  lookup at call time.
- **No `vision` role yet** (Shades P2-21, step 2 deferred until the team
  agrees on an image budget): when it comes, it is a new role whose entries
  must all have `supports.vision: true`, with its own per-server budget. Voice
  messages a shade hears go through `bot.gateway.transcription` (call type
  `voice_transcription`), not through the LLM layer.
- **Version** = first 12 hex chars of the SHA-256 of the canonical JSON;
  recorded on every call (`catalog_version`).
- **Override without redeploy**: put a full catalogue (same JSON) in the Redis
  key `gateway:llm:catalog`. Re-read at most every 60 s; invalid → ignored with
  an error log, the file stays in force; key deleted → back to the file.
- **Every model name and price shipped is a placeholder** (`"unverified": true`):
  check them against the provider's pricing page before real use.

### Usage tiers

| Tier | Spend vs the server's daily budget |
|---|---|
| 1 full | < 60 % |
| 2 economy | 60–85 % |
| 3 sober | 85–100 % |
| 4 minimum | ≥ 100 % |
| 5 pause | ≥ hard cap (`SHADES_BUDGET_HARD_CAP_PCT`, 150 %) |

- Budget: `SHADES_BUDGET_FREE_MICROS` or `SHADES_BUDGET_PREMIUM_MICROS`
  (premium via `utils.subscription.is_guild_premium`, handed to the gateway by
  `bot.py`; a failing lookup counts as free).
- Hysteresis: a server climbs back to a better tier only once it is
  `SHADES_BUDGET_HYSTERESIS_PCT` points under that tier's threshold. The last
  tier is kept in `shades:tier:{guild}:{day}`.
- Global pressure: past `SHADES_BUDGET_GLOBAL_SOFT_PCT` of
  `SHADES_BUDGET_GLOBAL_MICROS`, free servers drop one tier; past 100 %,
  premium too. Global pressure never pushes a server into pause (max tier 4).
- Days are UTC like the quota counters; keys expire after 48 h.
- Redis missing or failing → tier 3, warning logged, never an exception.
- `tier_override` on the request forces a tier (staff tools, evaluation).

### Calls

- Operations `llm_complete` and `llm_moderate`; `call_type` / quota type
  `llm_<role>` (`QuotaTarget.guild(guild_id, …)`, or global without a guild).
- Timeout per role (`GATEWAY_LLM_TIMEOUT_<ROLE>`), carried by
  `CallSpec.timeout`.
- **Fallback**: when the provider is down (circuit open, or retries exhausted
  on timeout / 429 / 5xx) or not configured, and the entry has a `fallback`,
  the call is replayed once on it (`resp.fallback_used`). The fallback is
  billed at the primary entry's prices. 4xx errors never fall back.
- Errors: 429 → `RateLimitError`; 5xx, connection error, unreadable 2xx body →
  `ProviderError` 5xx (retried); a 4xx content refusal → a normal response with
  `finish_reason="content_filter"`; other 4xx → `ProviderError` (not retried);
  timeout → `GatewayTimeoutError`. Unknown role, missing provider, tools sent to
  a model without tools → `ConfigurationError`.
- Invalid tool-call JSON from the model never raises: the `ToolCall` comes
  back with `invalid=True`, `raw_arguments`, `error`.

### Logging

`CallSpec.log_content=False` on every LLM call: the staff webhook shows the
call card (role, tier, cached tokens, cost, guild, CID) but **no prompt or
response attachment**. The `api_calls` row records role through `call_type`;
`estimated_cost` comes from the catalogue prices carried in
`metadata["pricing"]` (cached tokens included). API keys are never logged.

**Telemetry hook**: `bot.gateway.llm.set_telemetry_hook(fn)` — `fn(LLMCallRecord)`
is called after every call (success or failure), metadata only. An exception
in the hook is caught and logged. P1-09 plugs the spans there.

### Adding an LLM provider

1. OpenAI-compatible server: no code — set `LLM_COMPAT_NAME`,
   `LLM_COMPAT_BASE_URL`, `LLM_COMPAT_API_KEY` and reference the name as
   `provider` in the catalogue.
2. Other wire format: write `gateway/adapters/<provider>.py` handling the
   `llm_complete` / `llm_moderate` operations (input `spec.payload["request"]`,
   an `LLMRequest` dump, and `spec.payload["max_output_tokens"]`; output a
   `ProviderReply` / `ModerationVerdict` in `AdapterResult.data`, with
   `tokens_cached`), map errors to the typed ones above, register it in
   `Gateway.start()`.
3. Add `tests/gateway/llm/fixtures/<provider>/<case>.json` for every case in
   `fixtures/cases/` and a contract test like
   `tests/gateway/llm/test_openai_compat_contract.py`.
4. Point catalogue entries at it — after the evaluation set passes.

### Hard spend limit (`LLM_HARD_LIMIT_USD_PER_DAY`)

`gateway/hardlimit.py`, enforced in `GatewayExecutor.execute()` — the single
path of every provider call — for every `llm_complete`, whatever the caller.
The usage tiers *degrade*; this *refuses*.

1. Before the call, the **worst case** of every attempt the executor may make
   (`GATEWAY_MAX_RETRIES + 1`) is reserved: input tokens bounded by the UTF-8
   bytes of the serialized request + 2,000, priced at `max(input, cached) × 2`
   (cache writes); output = `max_output_tokens` at the output price.
2. A Lua script checks and reserves atomically in Redis:
   `spent + reserved + worst case <= limit`, or `HardLimitError` before any
   network call. Shared by all processes and concurrent calls.
3. After the call the reservation is released and the cost added: the real
   cost of a served attempt (uncached input at 2× on Bedrock), the **full worst
   case** of an attempt that may have been billed unseen (timeout, cut
   connection, 5xx, cancelled caller), and of a served attempt that reports no
   input tokens (missing usage is never trusted); 4xx / 429 cost nothing.
4. Fail closed: no limiter, no Redis, Redis error, limit 0, no price or a zero
   price in the catalogue, no `max_output_tokens` → refused. A settlement that
   cannot be written leaves the reservation counted for the rest of the day.
5. The Bedrock adapter also refuses any `llm_complete` without the
   reservation id the executor puts in `spec.metadata["hard_limit_reservation"]`.

Keys: `llm:hardlimit:spent:<YYYYMMDD>`, `llm:hardlimit:reserved:<YYYYMMDD>`
(48 h TTL). `HardSpendLimit.snapshot()` reads them.

Limits of the guarantee: it counts with the **catalogue prices** (a price set
below the real one lets the real bill pass the limit); it covers calls made
by Moddy's code only (the same key used anywhere else is not seen — keep an
AWS Budgets alert / action as an independent net); `llm_moderate` (OpenAI's
free endpoint) is not counted. Tests: `tests/gateway/test_hard_limit.py`
(200 parallel calls never pass the limit, timeouts, retries, Redis down).

### Server API keys (Shades P2-18)

A server can enter its **own key** (PLAN §14.3). Gateway side:
`gateway/llm/keys.py` (imported on first use) + `LLMClient` + one field of
`CallSpec`.

- **Encryption**: AES-GCM (12-byte nonce + ciphertext), associated data
  `guild_ai_keys:<guild_id>:<provider>` (a row copied to another server does
  not decrypt). Master key `GUILD_AI_KEYS_MASTER_KEY` (base64 of 32 bytes).
  **Absent or malformed → the feature is off** (nothing saved, nothing used,
  the `/config` screen says "not available yet"). Stored in `guild_ai_keys`
  (docs/infra/DATABASE.md); decrypted only for the duration of one call.
- **Supported providers**: `openai` only (`keys.SUPPORTED_PROVIDERS`). The key
  is used when the role's **tier-1** catalogue entry is on the key's provider;
  otherwise the call stays on Moddy. Adding a provider = an adapter that takes
  `spec.secret` as a per-request credential.
- **Which calls**: every non-safety role (`turn`, `gate`, `summary`,
  `gate_initiative`, `memory_extract`, `joke_adapt`). **Never** `moderation`,
  `judge` (decision P2-18, PLAN §19 q39) nor the guardrail adapters
  (`bot.gateway.guard`, Moddy's accounts).
- **What changes for that call**: `CallSpec.secret` (never in `payload` /
  `metadata`, hidden from `repr`) → `Authorization: Bearer <key>` for that
  request only; tier 1 (no Moddy tier, `tier_state` answers tier 1,
  `degraded_reason="own_key"`); no catalogue fallback provider; no Moddy hard
  limit reservation; no Moddy provider-account rate limit (`rate_cost={}`);
  zero prices in the logs and `cost_micros=0`, nothing added to Moddy's budget.
  **Still applied**: the guild quotas (`llm_<role>`), AI suspensions, the
  Shades member quotas, retries.
- **Circuit breaker**: an own-key call uses the breaker key
  `<operation>:own:<guild_id>` — a bad server key never opens Moddy's.
- **Failures** (`keys.classify_failure`): 401 / 403 → `auth`; 402, or a 429 /
  400 / 403 whose body says `insufficient_quota` (and similar) → `credit`. The
  adapter turns an own-key `429 insufficient_quota` into a 402 (not retried).
  On `auth` / `credit` the client calls `provider.report_failure(guild,
  provider, kind)` once, then replays the call on Moddy (`on_failure:
  fallback`) or raises `GuildKeyPausedError` (`pause`). 5xx / timeouts follow
  the normal retries and do not switch.
- **Validation**: `await bot.gateway.llm.check_key(provider, key, guild_id=…)`
  → `ok` / `invalid` / `unavailable`; operation `llm_key_check` = `GET
  /models` (free), through the executor (logged, no quota).
- **Masking**: with a secret, every provider body / connection error is passed
  through `keys.redact` (the key, and any key-shaped run) before it becomes an
  error text; the api_calls row and the webhook never carry the key.
  `tests/shades/test_own_key.py::test_the_key_appears_in_no_log_trace_or_error`
  searches logs, api_calls records, telemetry and errors of a turn.
- Wiring: `bot.gateway.llm.set_guild_key_provider(store)`; the store is
  `shades/own_key.py::GuildKeyStore`, installed by `cogs/shades.py` only when
  the master key is set.

### Amazon Bedrock (`provider: "bedrock"`)

`gateway/adapters/bedrock.py` + `gateway/llm/bedrock_wire.py` (pure). Set
`BEDROCK_API_KEY` (a Bedrock API key, sent as `Authorization: Bearer`; no
SigV4) and `BEDROCK_REGION`; the adapter registers as `bedrock`. One endpoint
for every hosted model: `POST /model/<model id>/converse`. The catalogue
`model` is the Bedrock model id or inference profile exactly as AWS lists it
(`us.…`, `eu.…`, `global.…`, or an ARN), URL-encoded by the adapter.

- `llm_complete` only. **Bedrock has no moderation endpoint**: the
  `moderation` role stays on `openai` (so `OPENAI_API_KEY` stays required).
- Leading system messages → Converse `system`; a later system message (the
  Shades reminder, the linter's regeneration note) stays in place as a
  `[System note]` text block of a user turn. Same-role messages are merged,
  tool results become `toolResult` blocks, empty text is dropped.
- Prompt cache: a `cachePoint` closes the system blocks when `cache_hint` is
  set (`BEDROCK_PROMPT_CACHE=false` turns it off). A request with tools gets a
  second one at the end of its messages (`BEDROCK_TAIL_CACHE=false` turns only
  that one off): the provider looks back from each point for the longest cached
  prefix, so the follow-up call of a tool loop reads the first call from the
  cache. Tools come first in the cached prefix: `actions.registry.select_relevant`
  returns its pick in declaration order so the same set is the same bytes, and
  `ai_tools.tools_for` keeps the previous turn's list (same requester, same
  channel, 10 min) while it still holds every tool the new words point to. Usage: Converse's
  `inputTokens` excludes cache tokens, so ours = `inputTokens +
  cacheReadInputTokens + cacheWriteInputTokens`; cached = cache reads.
  Cache **writes** cost more than plain input on Bedrock; the catalogue has
  no price for them, so a turn that writes the cache is under-estimated.
- JSON mode: asked in the system prompt (Converse structured output is model
  dependent and 400s on unsupported schemas); a surrounding code fence is
  stripped.
- `tool_choice`: `auto` / `required` (→ `any`) / a tool name. `none` drops the
  tools unless the history already holds tool blocks (then `auto`).
- **Per-model rules** (`bedrock_wire.model_rules`, matched on the base id
  inside the profile id): Claude Sonnet 5.5 and Haiku 5.5 reject a
  non-default `temperature` (dropped), Sonnet 5.5 rejects a forced tool choice
  (sent as `auto`), and both think by default, the thinking tokens counting
  against `maxTokens` (a 200-token gate would come back empty):
  `additionalModelRequestFields.thinking` is `disabled` on Haiku 5.5 and
  `between_tools` on Sonnet 5.5 (which rejects `disabled`). Other models are
  sent untouched. An entry's `reasoning.mode = adaptive` overrides that: no
  `thinking` field (these models think adaptively by default), an optional
  effort, and a forced tool choice downgraded to `auto` (forced tool use is
  refused while thinking).
- **Thought blocks**: `reasoningContent` blocks are never added to the text;
  when the answer carries tool calls they are kept opaque on
  `ProviderReply.reasoning` / `LLMResponse.reasoning`, and the brain puts them
  on the assistant message (`LLMMessage.reasoning`) so they are replayed
  unchanged before its `toolUse` blocks on the next call.
- Errors: 429 → `RateLimitError`; 408 / 424 (model timeout / model error) →
  retried as 504 / 502; a 4xx saying "content filter" → `content_filter`
  reply; `guardrail_intervened` / `content_filtered` stop reasons →
  `content_filter` with no text.
- Contract test: `tests/gateway/llm/test_bedrock_contract.py`, replies in
  `tests/gateway/llm/fixtures/bedrock/` (written from the Converse API
  reference, **not recorded from a real call**).

**Current catalogue (2026-12-11)**: every Shades role except `moderation` is
on Bedrock, global endpoint — Claude Haiku 5.5 for every role for now (the
Bedrock key is restricted to Haiku). `turn` tiers 1-2 and `judge` were on
Claude Sonnet 5.5 (`global.anthropic.claude-sonnet-5-5`); the catalogue
`_comment` keeps its prices to switch back. Tiers 1-2 keep tools and vision. Prices = Anthropic list price + 10 % (the
regional premium) so the hard limit errs on the safe side; the AWS pricing
page could not be read when they were set (`unverified`). Haiku 5.5 costs 5×
more above 100K input tokens: its `context_window` is 100000. Needs
`BEDROCK_API_KEY`: without it every Shades call fails (no adapter).

Example catalogue entry. **The prices are what the daily budget counts: a
zero or too-low price means that model is never limited.** Put the real AWS
prices (USD per million tokens) before pointing a role at it:

```json
"turn": {"*": {"provider": "bedrock", "model": "<inference profile id>",
               "price_in_per_mtok": "<real input price>",
               "price_out_per_mtok": "<real output price>",
               "price_cached_in_per_mtok": "<real cache-read price>",
               "context_window": 200000,
               "max_output_tokens": 1500,
               "supports": {"tools": true, "json": true, "vision": false},
               "fallback": {"provider": "openai", "model": "gpt-4.1-mini"},
               "unverified": true}}
```

---

### Joke sources (Shades P2-14): `gw.jokes`

`await bot.gateway.jokes.random(provider, payload)` → `{"jokes": [...]}`;
`gw.jokes.available(provider)`. Two adapters, both operation `random`, rate
rules keyed `(provider, "random")`:

- **`blagues`** (`gateway/adapters/blagues.py`, Blagues API, French): needs
  `BLAGUES_API_TOKEN` (`Authorization: Bearer`), disabled without it.
  `GET /api/random?disallow=…` or `/api/type/<type>/random`; types `global, dev,
  dark, limit, beauf, blondes`. No published limit: `BLAGUES_PER_MINUTE` 20,
  `BLAGUES_PER_DAY` 2000.
- **`jokeapi`** (`gateway/adapters/jokeapi.py`, JokeAPI v2, en/de/es/pt/fr):
  keyless (`JOKEAPI_ENABLED=false` turns it off). `GET /joke/<categories>` with
  `lang`, `blacklistFlags`, `safe-mode`, `amount` ≤ 10; code 106 = no joke
  (empty list). The API allows 120 requests/min: `JOKEAPI_PER_MINUTE` 60.

Checked on 2026-12-11 against both official pages (paths, auth, fields, JokeAPI
limit 120/min + 429 `Retry-After`, MIT licence, no quality guarantee outside
en/de; Blagues API publishes no limit nor terms). Called rarely: the service
(`services/jokes_service.py`) keeps a Redis pool per source and language.

LLM role **`joke_adapt`** (catalogue, timeout 20 s): adapts a joke to another
language (English instructions, JSON `{"works", "joke"}`), cached per joke and
language for all of Moddy.

### Guardrails (Shades P2-16): `gw.guard`

Specialised detectors of prompt attacks, dangerous content and sensitive data
behind one neutral format (`gateway/guard/types.py`): `await gw.guard.check(
GuardRequest(text, kind, language, guild_id, user_id, correlation_id))` →
`GuardVerdict(attack none|suspected|likely, categories, sensitive, scores,
providers, latency_ms, configured, unavailable, cached, failed)`. Never raises.
`kind` ∈ `user_input` / `third_party` / `output` / `memory_write`.

- **Catalogue** (`gateway/guard/catalog.py`, team only): steps per kind,
  thresholds (`suspected` 0.5, `likely` 0.9), `second_opinion` steps run only
  when the first detector **hesitates**; override with `SHADES_GUARD_CATALOG`
  (JSON, invalid → default kept). A step whose adapter is not configured is
  skipped; none left → `configured=False`.
- **Adapters** (operation `guard_check`, raw aiohttp, no SDK):
  `bedrock_guardrails` (`ApplyGuardrail`, `BEDROCK_API_KEY` as bearer,
  `BEDROCK_GUARDRAIL_ID`, numbered `BEDROCK_GUARDRAIL_VERSION`,
  `BEDROCK_GUARDRAIL_REGION` default `eu-west-1`) and `azure_content_safety`
  (Prompt Shields `text:shieldPrompt` for attacks — the text as `userPrompt`
  for `user_input`, as a document otherwise — and `text:analyze` for
  `output`; `AZURE_CONTENT_SAFETY_ENDPOINT` + `_KEY`). `openai_moderation`
  = the existing moderation role. Both read only when `SHADES_ENABLED` is on;
  disabled (no log line) when their settings are absent.
- No quota target (never degraded by tiers, always Moddy's own account, never
  a server's key), `log_content=False`, rate caps `BEDROCK_GUARDRAIL_PER_MINUTE`
  / `AZURE_CONTENT_SAFETY_PER_MINUTE` (300). Circuit breaker and retries: the
  executor's. Cache by fingerprint (`guard:cache:<sha40>`, 6 h, failures never
  cached). A failing step → `unavailable=True` (the shade goes restricted).
- Contract tests: `tests/gateway/test_guardrail_layer.py` (recorded shapes).

## Adding a New Provider

1. Create `gateway/adapters/my_provider.py` implementing `BaseAdapter`.
2. Register in `Gateway.start()`:
   ```python
   from .adapters.my_provider import MyAdapter
   if self.config.my_api_key:
       adapter = MyAdapter(self.config.my_api_key)
       await adapter.start()
       self._adapters["myprovider"] = adapter
   ```
3. Add a high-level client in `gateway/clients/` if needed.
4. Add quota_limits rows for the new call types.
5. Document the new `call_type` in the table above.

---

## Adding a New Call Type

1. Choose a `call_type` name (snake_case, descriptive).
2. Decide the quota targets (guild / user / both / none).
3. Add rows to `quota_limits` in `db/base.py::_init_tables` (or via SQL migration).
4. Use it in your cog:
   ```python
   from gateway import QuotaTarget
   result = await bot.gateway.ai.chat(
       ...,
       quota=[QuotaTarget.guild(guild.id, "my_new_type")],
       call_type="my_new_type",
   )
   ```
5. Document it in the Call Types table above.
