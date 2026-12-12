# Session: Shades P1-05 — gate and brain

**Date:** 2026-12-09
**Agent:** Claude Code, **Opus 5.5** (as the brief asks). Sonnet sub-agents
are not available in this environment (`model_not_found`), so the mechanical
parts (i18n keys, eval cases, docs) were done directly by the main session.
**Brief:** [docs/features/shades/sessions/P1-05-porte-cerveau.md](../features/shades/sessions/P1-05-porte-cerveau.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

Moddy now answers when called, on the test servers. The gate decides whether
to speak (no AI for a strong call, the `gate` role for an ambiguous one,
cooldowns, tier 5 pause). The brain builds a layered prompt (charter, code
rules, Moddy rules, Moddy personality, bounded context, reminder) whose first
three layers are byte-identical from turn to turn. It calls the `turn` role,
fixes the tone locally (one regeneration at most) and checks the output
(blocklist + moderation). The render sends plain text with no mention and no
link preview, while a real typing indicator runs. Every full turn (reply,
silence, blocked output, error) is stored in `shade_turns` in the background.

## Changes Made

New:
- `shades/charter.md` (v1, English; RL-01…RL-16, CR-01…CR-12; compact and
  long forms between markers) + `shades/charter.py` (parsed once,
  version = 12-hex SHA-256 of the file, consistency checks).
- `shades/gate.py`: `level`, `in_exchange`, `rate_check`, `pause_notice_due`,
  `ask_model`, `decide` → `GateDecision`; settings `SHADES_GATE_<FIELD>`.
- `shades/prompt.py`: `stable_prefix`, `build` → `Prompt(messages, prefix,
  cache_hint, version, charter_version)`, `pick_language`, `output_cap`,
  `is_long_request`, `channel_style`, `is_silence`.
- `shades/brain.py`: `TurnInput`, `TurnResult`, `BrainLimits`, `run_turn`.
- `shades/personality/lint.py` + `tics.json` (fr, en, es, pt, de).
- `shades/render.py`: `split_for_discord`, `send`, `TypingIndicator`,
  `should_reply`, `is_stale`, `allowed_mentions`.
- `shades/safety.py` (`check_input`, `check_output`) and `shades/provenance.py`
  (`wrap`, `neutralize`): the P1-06 hooks, with a minimal body.
- `shades/eval/README.md` (JSONL case format) + `shades/eval/cases/tone.jsonl`
  (16 cases, 8 fr + 8 en).
- Tests: `test_gate.py`, `test_charter.py`, `test_prompt.py`, `test_brain.py`,
  `test_lint.py`, `test_render.py`, `test_service_flow.py`, helper
  `shade_fakes.py`.

Modified:
- `shades/builtin.py`: `MODDY_PERSONALITY` (layer 3), `MODDY_REMINDER`
  (layer 6), `unicode_emojis = "rarely"`, `prompt_version()`.
- `services/shades_service.py`: full orchestration in `run_turn` (lock →
  batching → `check_input` → gate → full turn → render → conversation
  bookkeeping → turn record).
- `locales/*.json` (5): `shades.voice.error|cooldown|pause`.
- Docs: `CLAUDE.md` (tree + **exceptions to rules 1 and 3**),
  `docs/features/shades/PLAN.md` (§1 tree, "Ce qui est construit (P1-05)" in
  §4.3 / §4.4 / §5.2 / §10, §7 bis points to `shades/charter.md`, §19
  question 17), `docs/integration/REDIS_COMMUNICATION.md`,
  `docs/integration/SHADES_INTEGRATION.md` (`shade_turns` rows), brief
  criteria, README table, "10. Précisions" added to the P1-06 brief.

## Decisions & Rationale

- **The lock stays in the service**, around the whole turn (gate included),
  not in `brain.run_turn` as the brief wrote it. One place holds it, and the
  brain stays a pure "prompt in, checked text out" function that is easy to test.
- **Message layout**: `system` (layers 1-3, stable prefix) / `user` (layers
  4-5) / `system` (layer 6 reminder, last before generation). The cache hint
  is the prefix hash.
- **Silence marker** `[silence]` (also an empty answer). Silence on an
  existing conversation puts it to sleep (§4.6 "nothing to add").
- **Blocked output → silence**, not a short refusal, so the shade never hints
  at what was produced. If moderation is unavailable, nothing is sent (fails closed).
- **Reply without ping** (`REPLY_PINGS_AUTHOR = False`, `AllowedMentions.none()`
  on every send). A reply is used when someone else spoke after the question,
  or when several people spoke in the last messages.
- **Gate**: P1-04's `addressed` drives it (`yes` → strong, `maybe` →
  `gate` role). JSON `{"addressed", "confidence"}` as the brief asks. The
  "inner thought + motivation 1-5" of §3.2 a is left for initiatives (P2-10).
  Threshold 0.6, raised to 0.8 when exactly two people are exchanging. At
  tiers 4-5 an attentive participant without a call is not answered.
- **Cooldowns**: fixed one-minute windows, 6 full turns per channel and 20 per
  guild. After that: one sober notice per scope per 5 min, then silence. Redis
  failing here → `ok` (the turn lock and the tiers still bound the cost).
- **Gate refusals are not turns**: debug log only, nothing in `shade_turns`
  (no model output to store). The cooldown / pause / error phrases are i18n
  strings (`shades.voice.*`) in Moddy's voice, sent with the same mention-free render.
- **Language**: the requester's last messages are detected with the translate
  button's already-shared `py3langid` model (`bot.translate_button.detect`,
  no second copy in RAM). Fallback `guild_locale`. Shades speak fr / en / es /
  pt / de only. Another detected language → the server's language.
- **Permission pre-check before the turn**: without `send_messages`
  (`send_messages_in_threads` in a thread), no model is called at all.
- **Provider error** → one in-voice phrase per conversation (Redis
  `shades:errnote:*`, 1 h), then silence; outcome `error`. A failed Discord
  send is also recorded as `error` with `verdicts.send.status`.
- **Output cap**: 400 / 350 / 300 / 200 / 150 tokens by tier. Long-writing
  requests (keywords in the 5 languages) get 2 500 tokens.
- **Splitting**: a chat answer ≥ 400 characters with paragraphs becomes 2-3
  messages. Otherwise it is split under 2 000 characters at paragraphs, then
  lines, then words. A long code block is closed and reopened with its
  language. At most 6 messages per answer.

## Deviations from the plan / brief

- Lock held by the service, not by `brain.run_turn` (above).
- Blocked output gives silence (the brief allowed "refus court ou silence").
- Gate refusals are not recorded in `shade_turns`.
- `check_input` runs before the gate. With no Redis, the shade stays silent
  (no lock means no turn).
- PLAN §3.2 a "inner thoughts 1-5" is not used for the "called" gate (above).

## Verified / not verified

- **Verified** (tests, Discord / LLM / Redis simulated):
  - gate: strong call without AI, ambiguous → `gate` JSON in English,
    threshold raised mid-exchange, provider / JSON failures → silence,
    channel and guild cooldowns with one notice, tier 5 once per day,
    Redis down;
  - charter: ids unique and complete vs the plan, compact form, stable hash;
  - prompt: byte-identical prefix across two different turns, layer order,
    English-only, member text tagged and neutralised, language choice,
    output cap;
  - brain: silence, provider error, timeout, 45 s deadline, 6 iterations with
    tools, at most one regeneration, local fix, blocked output (flagged and
    moderation down), simulation flag;
  - lint in 5 languages;
  - render: 2 000-character split, words and code blocks intact, mentions and
    previews always off, missing permissions, threads, Forbidden / NotFound /
    HTTPException / network errors, typing not started before the turn and
    stopped after it;
  - end to end: "Moddy, ça va ?" → answer + conversation + turn row with
    versions and cost; "le bot moddy est cool" → gate only.
- **Not verified**:
  - nothing on a real Discord server;
  - nothing with a real model: the prompts, charter and personality were never
    run against a provider, so tone, gate accuracy and cache hits are untested;
  - the real `py3langid` detection path inside Shades (faked in the test);
  - the real PostgreSQL insert (the repository has its own test from P1-02).

## Tests

- `tests/shades/`: 77 new tests, all green.
- Full suite: **4885 passed, 2 skipped, 1 failed — pre-existing**
  (`tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  failing before this session, untouched).

## Criteria (brief §7)

- [x] "Moddy, ça va ?" answered in Moddy's voice; "le bot moddy est cool" goes
  through the gate — `test_service_flow.py` (simulated Discord / LLM).
- [x] No mention possible, no link preview — `test_render.py::test_mentions_always_neutralized_and_previews_suppressed`.
- [x] Stable prefix, everything of ours in English — `test_prompt.py`.
- [x] Every turn (reply, silence, refusal, error) recorded with versions and
  cost — `test_service_flow.py`.
- [x] Provider or Discord down → no crash, no technical message — `test_brain.py`,
  `test_service_flow.py::test_provider_down_one_short_phrase_then_silence`,
  `::test_discord_refusal_does_not_crash`.
- [x] `pytest` green (except the pre-existing failure).

## To review (team)

- **`shades/charter.md` v1 must be reviewed by Jules before launch (P1-09).**
  The plan calls the list a first draft "to validate together".
- Moddy personality v1 (`shades/builtin.py`), and the PLAN §19 question 17
  choices.

## Handoff

For **P1-06** (also written in its brief, "10. Précisions"):
- `safety.check_input(bot, perceived)` is called at the top of
  `services/shades_service.py::_turn`, before the gate.
- `safety.check_output(llm, text, …)` is called in
  `shades/brain.py::run_turn`, after the linter and before the render.
- `provenance.wrap(chunks, names=…)` is called in
  `shades/prompt.py::context_text`. Random delimiters must be described in
  the `user` message, not the stable `system` prefix.

For **P1-08**:
- Pass tools as `brain.TurnInput(tools=[ToolSpec, …])` plus
  `brain.run_turn(..., tool_handler=async fn(tool_calls) -> [LLMMessage(role="tool", …)])`.
  `tool_calls` are handled in `brain._generate`: an assistant message with
  `tool_calls`, then the handler's tool messages, then another model call,
  up to `BrainLimits.max_iterations`.
- `TurnInput.simulation` carries the module's simulation state.
- `CODE_RULES` in `shades/prompt.py` says "you have no tools": change it when
  tools arrive. It is in the stable prefix, so it should change once, not per turn.

## Known Issues / Follow-ups

- Pre-existing `test_translate_button` failure.
- The first language detection in a process loads `py3langid` (~1 s in a
  worker thread, ~60 MB). That model is shared with the translate button.
- Concurrent conversation writes are still last-writer-wins (P1-04). The turn
  lock covers a single conversation only.
