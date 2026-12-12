# 2026-12-10 — Amazon Bedrock adapter for the neutral LLM layer

## What was done
- New provider `bedrock` for `bot.gateway.llm`: Converse API, authenticated
  with a Bedrock API key sent as `Authorization: Bearer` (no SigV4, no SDK).
- `gateway/llm/bedrock_wire.py` (pure translation) and
  `gateway/adapters/bedrock.py` (HTTP, typed errors), registered in
  `Gateway.start()` when `BEDROCK_API_KEY` (or `AWS_BEARER_TOKEN_BEDROCK`) is set.
- Contract test on the 14 shared neutral cases + Bedrock-specific tests
  (Shades prompt layout, cache point, tool history, tool_choice, JSON mode,
  usage with cache tokens, retriable model errors, config).

## Files
- `gateway/llm/bedrock_wire.py`, `gateway/adapters/bedrock.py` (new)
- `gateway/config.py`, `gateway/__init__.py`
- `tests/gateway/llm/test_bedrock_contract.py`, `tests/gateway/llm/fixtures/bedrock/*.json` (new)
- `docs/infra/API_GATEWAY.md`, `docs/infra/RAILWAY.md`, `CLAUDE.md`

## Decisions
- Native Converse rather than Bedrock's OpenAI-compatible endpoint: every
  hosted model, explicit `cachePoint` (the Shades prefix is built for caching),
  real cache token counts.
- A system message after the first non-system message keeps its position as a
  `[System note]` user block (Shades puts its reminder after the context).
- JSON mode through the system prompt + code-fence stripping: Converse
  structured output is model dependent and refuses some schemas with a 400.
- The catalogue is **not** switched: no role points at `bedrock` yet. Moderation
  must stay on OpenAI (Bedrock has no moderation endpoint).

## Known issues / follow-ups
- Fixtures are written from the AWS Converse reference, not recorded from a
  real call: the first real call must be checked by hand.
- Cache-write tokens cost more than plain input on Bedrock; the catalogue has
  no price for them, so those turns are slightly under-estimated.
- Before pointing a role at Bedrock: real model id / inference profile and
  prices in `catalog.json`, then `make eval-shades` (and `--live`).

## Follow-up: hard spend limit
- `gateway/hardlimit.py` + `GatewayExecutor`: `LLM_HARD_LIMIT_USD_PER_DAY`
  (default 20 USD). Worst-case reservation of every attempt, atomic Lua check
  in Redis, settlement after the call (timeouts charged at the worst case),
  fail closed (no Redis, zero price, no output cap, limit 0). Bedrock adapter
  refuses a call without the reservation id.
- Why: with an unlimited key, the usage tiers only degrade quality; Redis
  down made them fail open and the global budget never stopped anything.
- Tests: `tests/gateway/test_hard_limit.py`; contract tests now pass prices
  and an output cap (the limiter refuses unpriced calls).
- Still open from the audit: the tiers themselves (Redis down → tier 3, tier 5
  only enforced by the gate) are unchanged; the hard limit is the backstop.
