# Session: Shades P1-01 — neutral LLM layer of the gateway

**Date:** 2026-12-08
**Agent:** Claude Code
**Brief:** [docs/features/shades/sessions/P1-01-gateway-llm.md](../features/shades/sessions/P1-01-gateway-llm.md)
**Branch:** `shades`

## Summary

The gateway can call a language model without knowing the provider:
`bot.gateway.llm.complete(LLMRequest(role="turn", ...))` returns an
`LLMResponse` (text, decoded tool calls, tokens incl. cached, cost in
micro-dollars, tier, catalogue version). `bot.gateway.llm.moderate()` returns
a `ModerationVerdict`. Per-server usage tiers (PLAN §5.4) are computed from a
daily budget in Redis, with hysteresis and global pressure. Everything goes
through the existing `GatewayExecutor` (quotas, provider rate limits, retries,
circuit breaker, logs). Existing AI features are untouched (they keep
`AIClient`). No provider SDK, no new dependency.

Nothing calls the layer yet: it is only exercised by tests (no real network
call was made in this session).

## Changes Made

New:
- `gateway/llm/__init__.py`, `types.py` — neutral Pydantic types
  (`LLMRequest`, `LLMMessage`, `ToolSpec`, `ToolCall` with safe decoding,
  `Usage`, `LLMResponse`, `ModerationVerdict`, `ProviderReply`, `LLMCallRecord`).
- `gateway/llm/catalog.json`, `catalog.py` — catalogue (role × tier),
  strict validation, integer micro-dollar prices, `estimate_cost`, Redis
  override `gateway:llm:catalog` (`CatalogStore`, 60 s refresh), refusal of
  degraded safety roles.
- `gateway/llm/tiers.py` — pure `compute_tier` / `global_pressure_level` /
  `apply_pressure` + `BudgetTracker` (Redis).
- `gateway/llm/openai_wire.py` — Chat Completions / moderations ⇄ neutral types.
- `gateway/adapters/openai_compat.py` — `OpenAICompatLLMOps` mixin
  (`llm_complete`, `llm_moderate`, typed errors) + `OpenAICompatAdapter`.
- `gateway/clients/llm.py` — `LLMClient` (`complete`, `moderate`,
  `tier_state`, `catalog`, fallback, budget, telemetry hook).
- `tests/gateway/llm/` — `test_types.py`, `test_catalog.py`, `test_tiers.py`,
  `test_openai_compat_contract.py`, `test_llm_client.py`, `llm_fakes.py`,
  `fixtures/cases/*.json` (14 neutral cases) + `fixtures/openai_compat/*.json`
  (recorded replies). 134 tests.

Modified:
- `gateway/adapters/openai.py` — mixes in the LLM operations (same session,
  provider name `openai`, existing reasoning-model knob translation,
  `prompt_cache_key` from `cache_hint`).
- `gateway/adapters/base.py` — `AdapterResult.tokens_cached`.
- `gateway/spec.py` — `CallSpec.timeout` (per call) and `CallSpec.log_content`.
- `gateway/executor.py` — honours both, passes cached tokens to the logger.
- `gateway/logger.py` — cost from the catalogue prices in
  `metadata["pricing"]` (cached tokens included), `llm_role` / `llm_tier` /
  `llm_feature` / `catalog_version` / `tokens_cached` in the entry.
- `utils/tech_logger.py` — role / tier / cached line on the API call card.
- `gateway/config.py` — `llm_*` settings + env vars, moderation rate rules.
- `gateway/__init__.py` — builds `self.llm`, optional compat adapter,
  `llm_available()`, `rebind()` updates the LLM Redis client.
- `bot.py` — hands `is_guild_premium` to the LLM client after gateway start.
- Docs: `docs/infra/API_GATEWAY.md` (new section *Neutral LLM layer* + env
  vars), `docs/infra/RAILWAY.md`, `docs/integration/REDIS_COMMUNICATION.md`,
  `CLAUDE.md` (tree + index), `docs/features/shades/PLAN.md` (§5.3, §5.4
  "what is built", §19 question 15), `docs/features/shades/README.md` (status).

## Decisions & Rationale

- **Adapter (brief §5.4)**: the LLM operations live in a mixin added to the
  existing `OpenAIAdapter` rather than in a separately named adapter. Calls to
  OpenAI therefore keep the `openai` provider name, so the OpenAI account's
  rate-limit rules (`("openai", model)`) and the circuit breaker apply as for
  every other OpenAI call, and no existing operation changes. The same code is
  reused by `OpenAICompatAdapter` for any other compatible base URL
  (`LLM_COMPAT_NAME` / `_BASE_URL` / `_API_KEY`), registered under its own
  name. Wire translation is pure (`openai_wire.py`) so a future adapter can
  copy the pattern.
- **Money**: integer micro-dollars everywhere; prices converted with
  `Decimal` at load; costs rounded up.
- **Catalogue `"*"`** shorthand for "every tier"; roles `gate`, `turn`,
  `summary`, `judge`, `moderation`. `embed` is not a catalogue role yet.
- **Tiers**: tier 5 (pause) only from the server's own hard cap (150 %);
  global pressure stops at tier 4 (pausing every server because of Moddy's
  global spend seemed too harsh). Free servers drop at 80 % of the global
  budget, premium at 100 % ("premium last"). A budget of 0 → tier 4.
- **Hysteresis** needs the previous tier: stored in `shades:tier:{guild}:{day}`
  (not listed in the brief, documented in REDIS_COMMUNICATION.md).
- **Safety roles** (`moderation`, `judge`) skip the tier lookup (one Redis
  round trip saved) and are always resolved at tier 1. Their cost is still
  added to the server and global budgets, as the brief says — **to validate**
  (see below).
- **Fallback** on: circuit open, retries exhausted on timeout / 429 / 5xx, or
  primary provider not configured. Never on 4xx or quota errors. The fallback
  is billed with the primary entry's prices (one price set per entry).
- **Content filter**: a 4xx whose body says `content_filter` /
  `content_policy_violation` becomes a normal reply with
  `finish_reason="content_filter"` so content refusals never trip the breaker.
- **Connection errors / unreadable 2xx bodies** → `ProviderError` 503 / 502:
  typed and retried, instead of raw aiohttp exceptions.
- **Content never in the staff webhook**: `CallSpec.log_content=False` on every
  LLM call (prompts would otherwise be attached as text files).
- **Premium**: the gateway has no `bot`; `bot.py` injects an async resolver.
  A failing lookup counts as free.
- **Capabilities**: sending tools / JSON mode to an entry that does not
  support them raises `ConfigurationError` instead of silently dropping them.
  Every `turn` tier therefore declares tool support.

## Deviations from the plan / brief

- Recorded in PLAN.md §5.3 / §5.4 ("Ce qui est construit (P1-01)").
- Brief asked for an `LLMRequest` without `tool_choice`; added as optional
  (`auto` by default when tools are given) since the body needs it.
- Extra Redis key `shades:tier:*` (hysteresis).

## Not verified (do not treat as facts)

- **Every model name and price in `gateway/llm/catalog.json`** is a
  placeholder (`"unverified": true`). Model names reuse the ones already in
  the repo (`gpt-5.6-luna`, `gpt-4.1-mini`); cached-input prices are guesses.
- `omni-moderation-latest`: free status and real limits not verified;
  local caps 100/min and 20 000/day (`OPENAI_MODERATION_RPM/RPD`).
- `prompt_cache_key` on OpenAI Chat Completions: sent from `cache_hint`, not
  checked against a live call.
- Budgets (0.02 $ free, 0.20 $ premium, 20 $ global per day) are placeholders.
- No live call to any provider was made; everything is tested on recorded
  replies.

## Known Issues / Follow-ups

- Pre-existing failure, unrelated to Shades and also on `main`:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  — the module was made opt-in in #426 (`DEFAULT_ENABLED = False`) but the test
  still expects it enabled by default. Not touched (out of scope).
- Questions for the team: PLAN §19 question 15 (real catalogue, budgets,
  whether safety calls count in a server's budget).
- `quota_limits` rows for the `llm_<role>` call types do not exist: they are
  unlimited, like the other call types today (the cost budget is the real
  limit).

## Handoff (P1-02, P1-05, P1-09)

- Signature: `await bot.gateway.llm.complete(LLMRequest(...)) -> LLMResponse`.
  `LLMRequest(role, messages, tools=[], tool_choice=None, response_format="text"|"json",
  json_schema=None, temperature=None, max_output_tokens=None, cache_hint=None,
  guild_id=None, user_id=None, correlation_id=None, feature=None, tier_override=None)`.
  Raises a `gateway.GatewayError` subclass on failure (`QuotaExceededError`,
  `RateLimitError`, `ModelRateLimitError`, `APIUnavailableError`,
  `GatewayTimeoutError`, `ProviderError`, `ConfigurationError`).
- Roles in the catalogue: `gate`, `turn`, `summary`, `judge`, `moderation`
  (`moderation` only through `moderate()`).
- `correlation_id`: set `LLMRequest.correlation_id` (and `moderate(...,
  correlation_id=)`) to the turn id; generated (uuid4) if absent. It is in the
  `api_calls` row, the webhook card and `LLMCallRecord`.
- Current tier of a server: `state = await bot.gateway.llm.tier_state(guild_id)`
  → `state.tier` (1–5), `state.spent_micros`, `state.budget_micros`,
  `state.global_pressure`, `state.premium`, `state.degraded_reason`. Names:
  `gateway.llm.catalog.TIER_NAMES`.
- Check availability with `bot.gateway.llm_available()`; `bot.gateway.llm` is
  `None` if the catalogue is invalid.
- Tool-call arguments arrive decoded; check `ToolCall.invalid` before using them.
- Telemetry (P1-09): `bot.gateway.llm.set_telemetry_hook(fn)`; `fn` receives an
  `LLMCallRecord` (metadata only) after every call, errors in `fn` are swallowed.
- Tests to reuse: `tests/gateway/llm/llm_fakes.py` (`FakeRedis`,
  `FakeSession`, `make_executor`).
