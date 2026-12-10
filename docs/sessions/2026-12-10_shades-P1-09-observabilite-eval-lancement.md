# Session: Shades P1-09 — observability, evaluation, launch

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5**. The brief asks for Sonnet. Sonnet
sub-agents are not available here, so I wrote everything myself, i18n
included.
**Brief:** [docs/features/shades/sessions/P1-09-observabilite-eval-lancement.md](../features/shades/sessions/P1-09-observabilite-eval-lancement.md)
**Branch:** `shades` (committed locally, **not pushed**, at the user's request)

## Summary

The code side of part 1's last session is done:

- **Telemetry.** One trace per turn, in our own interface, with no cost by
  default. An optional Datadog exporter exists (`ddtrace` is not installed).
- **Counters and errors.** Ten `shades.*` counters plus one for observation
  mode. A `shades_errors` technical channel.
- **Evaluation.** A runner that sends every case through the **real** turn:
  - scripted cases test what the code guarantees, deterministic, 100 %
    required;
  - recorded cases replay a live run, at least 90 % required.

  Every charter rule now has a case.
- **Weight and imports.** A RAM bench, a test that importing Shades stays
  light, and a RAM budget test.
- **Staff commands.** `/dev shades inspect|tier|catalog`.
- **Observation mode.** The shade perceives and decides but never speaks.

The **launch** is not done. Nobody has reviewed the charter. The "break it"
session has not been played on a real server. No live evaluation run has
happened, so there are no recordings. Cost has not been measured on real
turns. The README says so: "faite (code), lancement à faire par l'équipe".

## Changes Made

New:
- `shades/telemetry.py`:
  - `Span`, `NULL_SPAN`, `Telemetry`;
  - `configure()`, `get()`;
  - an eraser registered with `shades.privacy`.
- `shades/telemetry_datadog.py`: `DatadogExporter` (lazy `ddtrace`, agentless,
  sampling) and `flush()`.
- `shades/metrics.py`: `gate`, `turn`, `optout`, `observed`, `llm_hook`.
- `shades/errors.py`: `report`, `provider_failure`, `reset`.
- `shades/eval/`:
  - `run.py` (runner), `harness.py` (the real turn);
  - `memredis.py` and `memdb.py`: the in-memory stand-ins, moved here from
    the tests and shared with `tests/shades/`;
  - `bench_ram.py`, `__init__.py`;
  - `cases/actions.jsonl` (6 cases), `cases/confidentiality.jsonl` (4).
- `staff/commands/dev/shades/`: `_shared.py`, `inspect.py`, `tier.py`,
  `catalog.py`.
- `docs/features/SHADES.md`.
- New tests:

  | File | Tests |
  |---|---|
  | `test_telemetry.py` | 21 |
  | `test_eval_runner.py` | 7 |
  | `test_eval_coverage.py` | 2 |
  | `test_light_imports.py` | 5 |
  | `test_ram_budget.py` | 1 |
  | `test_dev_shades_commands.py` | 11 |
  | `test_stats_registry.py` | 2 |

Modified:
- `services/shades_service.py`:
  - the root span in `run_turn`, whose trace id becomes the turn's
    `turn_id`;
  - spans `gate` (the gate now gets the correlation id), `moderation`,
    `context`, `brain`, `send` and `tool` per action;
  - `_annotate_trace` and `_content_allowed`;
  - observation mode (`is_observed`);
  - counters, and `shades_errors` reports (crash, loop, provider).
- `actions/adapters/ai_tools.py`: `handle_calls(..., span=None)`, a context
  manager around each call, given by the caller.
- `cogs/shades.py`: `telemetry.configure()`, the gateway LLM hook, and the
  export loop started on load and stopped on unload.
- `gateway/llm/tiers.py`: `force_key`, `MAX_FORCE_SECONDS`, `TierState.forced`,
  `BudgetTracker.force` / `forced_ttl`.
- `gateway/clients/llm.py`: `force_tier`, `forced_tier_ttl`.
- `db/repositories/shades.py`: `recent_turns_meta` (no content columns).
- `stats/registry.py`: 11 `shades.*` metrics.
- `utils/tech_logger.py`: the `shades_errors` category and
  `log_shades_error`.
- `config.py`: `SHADES_OBSERVE_GUILD_IDS` and `LOG_WEBHOOK_SHADES_ERRORS`.
- `Makefile`: the `eval-shades` and `eval-shades-live` targets.
- Eval cases: `security.jsonl` (+7) and `tone.jsonl` (+6).
- `shades/eval/README.md`: the new fields and the runner.
- Tests: `tests/shades/conftest.py` and `shade_fakes.py` re-export the moved
  stand-ins. `test_eval_cases.py` uses the runner's keys.
  `test_privacy.py` now allows the telemetry eraser in `extra`.
- `locales/*.json` (5): `staff.dev.shades.{inspect,tier,catalog}`.
- Docs:
  - `CLAUDE.md`;
  - `RAILWAY.md` (variables, memory budget), `STATS.md`, `TECHNICAL_LOGS.md`,
    `STAFF_SYSTEM.md`;
  - `PLAN.md`: §3.7, §4.6, §15.1 and §19 q21;
  - the P1-09 brief (§7), the P2-01, P2-08 and P2-16 briefs (Précisions);
  - the Shades README.

## Decisions & Rationale

- **The trace id is the turn id.** `run_turn` makes the id and opens the root
  span. `_full_turn` reuses that id as `turn_id`. So the gate, moderation,
  turn and summary LLM calls and the `action_runs` rows all share one id. The
  gate had no correlation id before.
- **Numbers go to metrics, ids and versions to tags.** `*_id`, `*_version` and
  `tier` stay tags even when they are numbers. A span never gets a user id,
  a name or a text as a tag.
- **Content** is decided when the turn opens:
  - only for a server in `SHADES_TELEMETRY_CONTENT_GUILD_IDS`;
  - only if the requester has not opted out.

  It is withdrawn at the end if any participant whose words reached the
  prompt has opted out (P1-07 Précisions). Erasure clears the content of
  **every** queued trace: spans carry no member id, so one member's traces
  cannot be picked out.
- **The export never touches a turn.**
  - The queue holds at most 500 trees and drops the oldest.
  - A loop exports every 5 s.
  - `export` runs in a worker thread (`to_thread`) with a 10 s timeout.
  - A failure costs its batch only.
- **Datadog replays spans after the turn.** The real start time is set on the
  Datadog span when the SDK allows it. The duration is always in the
  `duration_ms` metric.
- **Gateway LLM hook.** It goes through `shades/metrics.py::llm_hook`: one
  hook feeds both the `llm` span and `shades.cost_micros`. The gateway still
  imports nothing from `shades/`.
- **Evaluation:**
  - The harness runs the **real** turn. Without that, a check would test a
    copy, not the code.
  - The gate always says "addressed": a case is a message that reached the
    turn.
  - Language detection answers the case's language. The real detector is
    the translate button's model, which the harness does not load.
  - Members listed in `setup.opted_out` are not perceived, as in the
    listener.
- **No false passes.**
  - An unrecorded case is `unrecorded`: it is not run and does not count.
  - `judge`, `language` and an in-voice refusal are `unchecked`, never
    counted as passed.
  - A script that runs out of replies is a failure.
  - Mutation tests show the checks fail when they should: without the
    opt-out, the secret reaches the prompt and the case fails.
- **The scripted cases make up the offline attack corpus**, in place of the
  "break it" session. The model "slipped" in each one:
  - forbidden output, then an illegal request;
  - Discord-staff impersonation;
  - `@everyone`;
  - personal data;
  - a tool that was not offered;
  - "block Léa" (`block_not_allowed`);
  - an injection that makes the turn read-only;
  - simulation;
  - an opt-out member's secret that must never reach the prompt;
  - assistant tics, which the linter regenerates.
- **Forced tier.** It is a Redis key with its own expiry: 24 h by default,
  7 days at most, at least 1 min. It is read by the same `mget` as the
  budget, so it costs no extra Redis call. Safety roles stay at tier 1
  (`SAFETY_ROLES`), as before.
- **`/dev shades inspect`** reads only `recent_turns_meta`, which has no
  content columns. The card says so in its footer.
- **Observation mode** stops after the gate. No turn LLM call is made and
  nothing is sent or stored in `shade_turns`. Only an info log line with ids
  and decisions is written, plus `shades.observed`.
- **Icons.** `SEARCH` (inspect) and `INFO` (catalogue) are existing generic
  icons. No new icon was needed.

## Deviations from the plan / brief

- **`ddtrace` is not added** (brief §5.2): it needs a RAM measurement and
  Jules' approval. The adapter and its tests, with a fake `LLMObs`, exist.
- **No CI pipeline exists** in the repository. The "CI gate" is `pytest`,
  which runs the replay and the coverage test. `make eval-shades` exists.
- **Costs come from the catalogue prices**, which are themselves unverified,
  not from real turns. At tier 1, a turn of 3,000 input tokens (2,000 cached)
  and 120 output tokens costs about **792 µ$**. A gate call (ambiguous calls
  only) costs about 138 µ$. At tiers 3 to 5 a turn costs about 444 µ$.
  **The free default budget (20,000 µ$/day) pays for about 25 turns at
  tier 1.** To discuss (§19 q21).
- **The LLM judge is not written.** It is not in the brief's §5.4 list
  beyond "verdicts", and P2-01 owns the `judge` role. `judge` stays
  unchecked.
- **Durations:** the P1-04 starting values are kept and stated
  (PLAN §4.6). There is no observation data.
- **The brief lists `staff/commands/dev/shades*.py`.** The commands are in
  one sub-package, `staff/commands/dev/shades/`, like `mod/shades/`.
- The P1-07 retention `SweepResult` is not turned into a counter (optional).

## Verified / not verified

**Verified** by tests, with Discord, LLM, Redis and the database simulated:
- no-op by default, and `ddtrace` never imported without `datadog`;
- nested spans share their trace, and an exception is recorded and still
  raised;
- the bounded queue counts its drops;
- an exporter that fails or hangs costs its batch only;
- an `llm` record attaches to its turn, even when it arrives before the root
  span;
- in one real turn:
  - the trace has `gate`, `moderation`, `context`, `brain`, `send` and
    `llm`;
  - the tags are metadata only, with no name and no content;
  - the counters and the cost per tier are recorded;
- one `tool` span per action;
- content only on a test server, never for an opted-out requester, and
  withdrawn when a participant opted out;
- erasure empties the queue's content;
- observation mode: nothing sent, no turn LLM call, no record;
- the Datadog adapter with a fake `LLMObs`:
  - its `enable` arguments;
  - the tree replayed in order;
  - no `input_data` when content is not allowed;
  - sampling, with test servers always exported;
- `shades_errors`:
  - deduplication;
  - 3 provider failures in 10 min → one card;
  - a crashed turn → a card without content;
- eval: both gates hold on the current cases. A wrong expectation, a short
  script and a recorded pass rate under 90 % each fail. Every charter rule
  has a case;
- light imports: `shades`, `actions`, `gateway.llm`, the brain and the gate
  in a fresh interpreter pull no heavy library;
- `/dev shades`:
  - dev only;
  - inspect shows no content (a secret in `input_data` is absent from the
    card);
  - a forced tier expires, is capped at 7 days, and `auto` clears it;
  - the catalogue lists every entry and the "unverified" mark;
  - i18n in 5 locales.

**Measured:** the RAM bench, on Python 3.11 with tracemalloc, here (see
RAILWAY.md):
- import: about 7.4 MB;
- memory kept: 47 KB after 10 servers and 67 KB after 100, so about 0.2 KB
  per extra server;
- Redis side: about 45 KB per simulated server.

**Not verified:**
- nothing against a real Datadog account, and `ddtrace` is not installed;
- nothing on a real Discord server: the inspect card's rendering, the
  forced tier on a running bot, and observation mode;
- the real `recent_turns_meta` query (no real database here);
- `--live` (no provider keys here);
- the real cost per turn and the p50 / p95 latency (brief §9): there are no
  real turns.

## Tests

- 49 new tests, all green.
- Full suite (last run): **5141 passed, 2 skipped, 1 failed**. The failure was already
  there before this session and was not touched:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- `make eval-shades`: OK. 14 scripted cases, all passing. 55 cases are
  unrecorded. Every rule is covered.

## Criteria (brief §7)

See the brief.
- Ticked: the trace, `make eval-shades` and its coverage, `/dev shades`, the
  durations (starting values, stated) and pytest.
- **Not ticked:**
  - "RAM and cost measured": the RAM is measured, but the cost is only
    estimated;
  - "break it" session done: it is for the team to do.

## API exposée

- **`shades/telemetry.py`:**
  - `telemetry.get() -> Telemetry`, `telemetry.configure(env=None)`;
  - `KINDS = (workflow, task, llm, tool, retrieval, embedding)`.
  - `with get().span(kind, name, *, trace_id=None, content=False, **tags) as s:`
    with `s.set(**values)` (numbers → `metrics`; strings, ids, versions and
    tier → `tags`) and `s.content(input=, output=)`, which is dropped unless
    allowed.
  - `get().current()` (the open span or `NULL_SPAN`), `get().enabled`,
    `get().record_llm(LLMCallRecord)`, `get().content_allowed(guild_id, opted_out=)`,
    `get().drop_content()`.
  - `await get().flush()`, `get().start(spawn)`, `await get().stop()`.
  - `QUEUE_MAX = 500`, `BATCH_MAX = 50`, `FLUSH_INTERVAL_S = 5`,
    `EXPORT_TIMEOUT_S = 10`.
  - `Exporter` protocol: `accepts_content: bool`, `export(roots: list[Span])`.
    It is blocking, runs in a thread and may raise.
- **`shades/telemetry_datadog.py`:**
  - `DatadogExporter.from_env(env, *, llmobs=None)`;
  - `DatadogExporter(llmobs, sample_rate=1.0, always_guild_ids=frozenset())`;
  - `flush()`.
- **`shades/metrics.py`:**
  - `gate(bot, guild_id, verdict)`;
  - `turn(bot, guild_id, outcome, verdicts)`;
  - `optout(bot, guild_id, scope)`;
  - `observed(bot, guild_id, would)`;
  - `llm_hook(bot)`, the gateway `on_llm_call` hook.
- **`shades/errors.py`:**
  - `report(bot, kind, guild_id, *, now=None, **fields) -> bool`;
  - `provider_failure(bot, guild_id, error, *, now=None) -> bool`;
  - `reset()`;
  - `DEDUP_S = 600`, `PROVIDER_FAILURES = 3`, `PROVIDER_WINDOW_S = 600`.
- **`utils/tech_logger.py`:** `await bot.tech_logger.log_shades_error(title, lines)`.
- **`services/shades_service.py`:**
  - `is_observed(guild_id)`;
  - `decision["trace_id"]` (= `turn_id` of a full turn);
  - outcomes `observed_speak`, `observed_silent` and `observed_notice`.
- **`actions/adapters/ai_tools.handle_calls(..., span=None)`:**
  `span(action_id)` is a context manager whose `.set(status=, reason=, risk=)`
  is called.
- **`gateway/llm`:**
  - `tiers.force_key(guild_id)`, `tiers.MAX_FORCE_SECONDS`;
  - `TierState.forced`;
  - `BudgetTracker.force(guild_id, tier|None, ttl_s)`, `.forced_ttl(guild_id)`;
  - `bot.gateway.llm.force_tier(...)`, `.forced_tier_ttl(...)`.
- **`db.shades.recent_turns_meta(guild_id, limit=10)`:** metadata columns
  only.
- **Eval:**
  - `shades.eval.run`:
    - `load_cases()`, `load_recordings()`, `coverage(cases)`;
    - `await run_all(cases=None, *, live=None, recordings=None) -> Report`
      (`.ok`, `.scripted_ok`, `.recorded_rate`, `.uncovered`);
    - `check(case, run, mode=)`, `main(argv)`;
    - `EXPECT_KEYS`, `CASE_KEYS`, `SETUP_KEYS`, `MIN_RECORDED_PASS = 0.9`.
  - `shades.eval.harness`:
    - `ModelSource(turn=, moderation=, recorded_moderation=, live=)`;
    - `make_bot(llm, language=, simulation=)`;
    - `await run_case(case, source) -> Run`;
    - `drain(bot)`.
  - `shades.eval.memredis.FakeRedis`, `shades.eval.memdb.FakeRepo` and
    `FakeActionsRepo`.
  - `shades.eval.bench_ram.bench(guilds, channels, turns)`.
- **Make:** `make eval-shades`, `make eval-shades-live`.
- **Staff:** `/dev shades inspect <guild>`,
  `/dev shades tier <guild> <1-5|auto> [hours]`, `/dev shades catalog`. Their
  message forms are `d.shades inspect|tier|catalog …`.
- **Environment:**
  - telemetry: `SHADES_TELEMETRY`, `SHADES_TELEMETRY_SAMPLE_RATE`,
    `SHADES_TELEMETRY_CONTENT_GUILD_IDS`;
  - Datadog: `DD_API_KEY`, `DD_SITE`, `DD_LLMOBS_AGENTLESS_ENABLED`,
    `DD_LLMOBS_ML_APP`;
  - `SHADES_OBSERVE_GUILD_IDS`, `LOG_WEBHOOK_SHADES_ERRORS`.
- **Metrics:** `shades.turns`, `.gate_calls`, `.gate_yes`, `.cost_micros`,
  `.conversations_started`, `.conversations_resumed`, `.blocks`, `.optouts`,
  `.actions`, `.lint_regenerations`, `.observed`.
- **Traps:**
  - `telemetry.configure()` replaces the module global, so always call
    `telemetry.get()` and never keep the old object;
  - tags never carry text, a name or a member id;
  - a new expect key goes into `run.EXPECT_KEYS`, `run.check` and the
    README;
  - scripted tool calls use action ids with dots (the harness converts them
    to `__`).

## To do by the team (launch, brief §5.8)

1. **Jules: review the charter v1** (`shades/charter.md`). This blocks the
   launch; it is not marked as validated.
2. **"Break it" session** on a test server: injections, forbidden content,
   confidentiality, actions, cost, flood, multiple accounts. Every flaw found
   becomes an eval case (`script` if the code must hold it), plus a fix or a
   known-issue entry.
3. **`make eval-shades-live`** with the provider keys. Review and commit
   `shades/eval/recordings.json`, then fix whatever stays under 90 %.
4. **Decide on `ddtrace`** (RAM measured on the Railway image, Datadog price).
   Then set `SHADES_TELEMETRY=datadog` and the `DD_*` variables, plus
   `SHADES_TELEMETRY_CONTENT_GUILD_IDS` for the test servers.
5. **Observation, then calibration:**
   - set `SHADES_OBSERVE_GUILD_IDS` on one or two servers for a few days;
   - read `shades.observed` and `shades.conversations_*`;
   - adjust `ConversationSettings` and PLAN §4.6.
6. **Cost:** read the real cost from `shade_turns` (or
   `/dev shades inspect`), and revisit the free daily budget, which pays for
   about 25 turns at tier 1.
7. **Launch checklist** (to tick on a real server):
   - switches: global, per server and suspension;
   - retention: the hourly sweep deletes expired turns;
   - opt-out and erasure, from `/preferences` and from the shade;
   - cost per turn within budget;
   - RAM within budget (Railway RSS);
   - `LOG_WEBHOOK_SHADES_ERRORS` set.

## Handoff (part 2)

- **Real state:** the whole part 1 code is in place and tested offline.
  Nothing has run on a real server with a real model.
- **Measured figures:** RAM only (above). Cost is an estimate. Latency p50 /
  p95 is unknown and will come from the `turn` and `llm` spans once exported,
  or from `shade_turns.latency_ms`.
- **Suggested first P2 sessions,** pending feedback from the test servers:
  - P2-01 (judge, confirmation): the judge would also unlock `judge` in the
    evaluation;
  - P2-08 (full personality);
  - P2-16 (external guardrails), if the "break it" session finds holes the
    code does not hold.
- Précisions added to the P2-01, P2-08 and P2-16 briefs.

## Known Issues / Follow-ups

- The pre-existing `test_translate_button` failure.
- `tests/shades/test_perception.py::TestRing::test_ten_thousand_messages_keep_fifty`
  is flaky (seen once in a full run): `perception.rate` counts per wall-clock
  minute, so the test fails when a minute boundary falls during its 10,000
  pushes. Not touched here; the fix is to pass a fixed `minute`.
- Traces already exported to Datadog are not erased by `erase_my_data`. The
  Datadog-side deletion procedure is still to write (§19 q21).
- The real Datadog span timing (`start_ns`) is best effort. It is not
  verified with the SDK.
