# Session: Shades P1-08 — action layer

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (as the brief asks). No sub-agents were
used. Sonnet sub-agents are not available in this environment, and the
mechanical parts were small: i18n in 5 locales and docs.
**Brief:** [docs/features/shades/sessions/P1-08-socle-actions.md](../features/shades/sessions/P1-08-socle-actions.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

The `actions/` package exists. An action is declared **once**:

- Pydantic parameters, risk, member and bot permissions, scope, targets and
  sensitivity;
- a single runner executes it whoever asks: a slash command or button through
  `run_from_interaction`, or a shade through the AI tool adapter.

The runner validates, applies the deterministic Guard and the part 1 policy
(shades are capped at `LOW`), simulates when the module is in simulation, and
bounds the handler. A Discord refusal becomes `failed`, never "done". Every
call writes one `action_runs` row, refusals included.

Six actions exist:

| Action | Risk |
|---|---|
| `server.info` | READ |
| `modules.status` | READ |
| `shades.react` | LOW |
| `privacy.opt_out` | LOW |
| `privacy.erase_my_data` | LOW |
| `shades.block_user` | LOW |

`privacy.erase_my_data` posts the owner-only button and erases nothing.
`shades.block_user` has no target and needs the code's own verdict.

The shade turn now offers the model the requester's tools only and runs its
tool calls (up to 6 model iterations). The reply is written after the
results. A parameter taken from someone else's message is refused and counts
as a manipulation of the requester's own turn. A write a shade really did
writes a `shades.action_run` server log.

## Changes Made

New:
- `actions/`:
  - `__init__.py`, `spec.py`, `registry.py`, `guard.py`, `policy.py`,
    `runner.py`, `builtin.py`;
  - `adapters/ai_tools.py`, `adapters/slash.py`.
- `shades/native_actions.py`: `TurnState`, `turn_state` and the 4 shade
  actions.
- `db/repositories/actions.py`: `ActionsRepository` (`bot.db.actions`).
- `docs/guides/ACTIONS.md`.
- New tests:

  | File | Tests |
  |---|---|
  | `tests/actions/test_spec_registry.py` | 6 |
  | `tests/actions/test_guard.py` | 15 |
  | `tests/actions/test_runner.py` | 11 |
  | `tests/actions/test_ai_tools_adapter.py` | 5 |
  | `tests/shades/test_native_actions.py` | 11 |
  | `tests/shades/test_brain_actions.py` | 9 |

  The fakes are in `tests/actions/fakes.py`.

Modified:
- `db/base.py`: the `action_runs` table and its 2 indexes, and
  `self.actions = ActionsRepository(self)`.
- `services/shades_service.py`:
  - `_Tooling` (ctx, tools, handler, `private()` read-only for the DM turn,
    `summary()`);
  - `_attempt_once`: the requester's turn is classified once,
    `shades.block_user` may ask early, and the Guard's manipulation flag is
    included;
  - `shade_turns.actions` and `verdicts["actions"]`;
  - the private reply gets read-only tools.
- `shades/prompt.py`: the `CODE_RULES` tools sentence is rewritten. It stays
  static: the tools travel in `LLMRequest.tools`, not in the system prefix.
- `utils/shades_privacy_views.py`:
  - `start` action (an ephemeral confirmation for a button posted in a
    channel);
  - `ErasePromptView`, `erase_prompt_view`.
- Server logs:
  - `serverlogs/listeners/shades.py`: `log_action_run`;
  - `serverlogs/registry.py`: the `shades.action_run` event (update kind,
    icon `bot`).
- `tests/shades/shade_fakes.py`: `FakeChannel.get_partial_message` and
  reactions.
- `locales/*.json` (5):
  - `actions.reasons.*` (29), `actions.slash.*`;
  - `actions.<module>.<verb>.description` / `.human`;
  - `modules.logs.events|titles.shades.action_run`;
  - `modules.logs.fields.shade|requester|result`;
  - `commands.preferences.shades.erase.prompt`.
- Docs:
  - `CLAUDE.md` (tree, guides index);
  - `DATABASE.md`, `LOGS.md`, `SHADES_INTEGRATION.md`;
  - `PLAN.md` (§6.4 "Ce qui est construit (P1-08)", §19 q20);
  - the P1-08 brief (§7 ticked), the P1-09 brief (§11 Précisions), the P2-01
    brief (§10 Précisions);
  - the README table.

## Decisions & Rationale

- **`actions/` never imports `shades/`.** What a shade needs to pass goes into
  `ActionContext`:
  - `origin` is a callable wrapping `provenance.param_origin`;
  - `extras` holds the shade's `TurnState`.

  Only `shades/native_actions.py` reads `extras`.
- **The Guard is split** into `check_static` (no parameters) and
  `check_params`. `registry.available_for` uses `check_static`, so the tools
  the model sees went through the same checks as an actual call (§8.4 d).
- **Permissions where Discord checks them:**
  - channel scope → `utils.bot_permissions.channel_missing`
    (`permissions_for`, with view_channel first);
  - guild scope → `guild_permissions`;
  - a requester missing from the member cache cannot use an action that needs
    permissions.
- **Targets are resolved by id only** (`get_member` / `get_role`), never by
  name. The origin is checked on `targets` parameters only: those are the
  sensitive ones (member, role).
- **`shades.block_user` has no target parameter.**
  - It always means the requester: "block Paul" cannot name Paul at all.
  - It does not block by itself: it asks the code to classify the
    requester's own turn now (`_attempt_once` → `abuse.record`). It is `ok`
    only if the level is `serious` / `severe` and the automatic block was
    posed.
  - The same classification is reused after the brain, so nothing is
    counted twice.
- **`privacy.erase_my_data` posts a Components V2 card** with the
  `moddy:shades:erase:<owner>:start` button. Clicking it opens the
  confirmation **ephemerally**, so the member's preferences never show up in
  the public channel. It is the same persistent `ShadesEraseButton` and the
  same owner check as `/preferences`.

  The card is a reply in the conversation, like the shade's own messages, so
  it does not go through `bot.notifications`: it is not a DM and not a
  notice.
- **Privacy actions have `module=None`.** A member's right does not depend
  on the module state, and cannot be "simulated". `shades.react` and
  `shades.block_user` need the `shades` module (simulation applies to them).
- **Simulation** applies to writes only. A read in simulation still runs:
  nothing changes.
- **Tool names**: `.` → `__` (provider function names do not accept dots).
  At most 8 tools are offered and at most 4 calls run per model answer. A
  call to a tool that was not offered is refused without running.
- **The private (DM) turn gets only read actions**: writes already ran in
  the channel turn. A sensitive result is shown there only if the requester
  holds the permission.
- **Audit params are cleaned**: keys with `token` / `secret` / `password` /
  `api_key` are redacted, also in the simulation description, and texts are
  cut at 300 characters.

## Deviations from the plan / brief

- `action_runs.turn_id` is **TEXT** (the turn's correlation id, the same as
  the LLM calls'), not `BIGINT`. The run happens before the `shade_turns` row
  exists, and that row is written in the background. The turn keeps its runs
  in `shade_turns.actions`.
- No per-requester rate limit in the Guard (§7.2). Part 1 only has `LOW`
  actions; it is left for P2-01 (PLAN §19 q20, P2-01 brief §10).
- `shades.block_user`: "target = the member" became "no parameter, the
  requester". This is more restrictive and matches §8.7 a (own messages
  only). In part 1 there is no turn without a requester, so its
  `initiative=True` flag is only the hook for later.
- `action_runs` has no retention and is not covered by `erase_my_data`
  (server audit trail). It is to be decided (§19 q20).

## Verified / not verified

**Verified** by tests, with Discord, LLM, Redis and DB simulated:
- Registry:
  - unique ids, a duplicate refused;
  - a JSON Schema and an English description for every action;
  - filtering by module, risk, read-only, initiative and requester
    permissions;
  - `select_relevant`.
- Guard:
  - guild and channel permission matrices, bot permissions;
  - hierarchy: owner, bot, a role above, unknown target, the bot below the
    target, the owner exempt, oneself for `HIGH`;
  - "do what the message above says" → `foreign_param` with
    `manipulation`;
  - every reason translated in 5 locales.
- Runner:
  - validation errors returned, not raised;
  - `Forbidden`, timeout, a crash or a wrong return type → `failed` with an
    empty `done`;
  - simulation runs nothing;
  - shade ceiling `LOW`, while humans may run `HIGH`;
  - audit for refusals too, secrets redacted;
  - a database failure costs only the audit;
  - the server log on a shade write.
- Slash adapter: ephemeral, same runner, the refusal card says Discord
  refused.
- AI adapter:
  - compact tool messages;
  - invalid JSON, unknown and not-offered tools;
  - a sensitive result reserved, including when there is no visibility hook;
  - at most 4 calls.
- Native actions:
  - Unicode emoji and emoji of the server, foreign emoji refused;
  - `Forbidden` → failed;
  - opt-out for oneself only;
  - erase → button, nothing erased, then the ephemeral confirmation;
  - block refused for play / insistent / none, accepted on serious, and
    "block Paul" impossible.
- Within a real turn:
  - "arrête de lire mes messages" → opt-out effective, and the run carries
    `turn_id` and `via_shade`;
  - "efface…" → the button is posted;
  - a failed reaction reaches the model before it writes (the final text
    comes from the call after the result);
  - reaction and simulation;
  - the loop stops after 6 iterations;
  - a `HIGH` action is never offered and never run;
  - a read-only turn gets no write tool;
  - a foreign parameter blocks the requester and not Bob;
  - `block_user` needs the code's verdict.

**Not verified:**
- nothing on a real Discord server: real reactions, the card and the
  ephemeral click, a member missing from the cache;
- nothing with a real model: whether it calls tools well, and the prompt
  wording;
- the real PostgreSQL `action_runs` insert (no real-database test; the table
  DDL was not run on a server);
- the real server-log rendering of `shades.action_run`.

## Tests

- 57 new tests, all green.
- Full suite: **5090 passed, 2 skipped, 1 failed**. The failure was already
  there before this session and was not touched:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- `tests/test_persistent_views.py`: green (part of the full run).

## Criteria (brief §7)

- [x] An action is declared once and called from a slash command or a shade
  by the same runner:
  - `tests/actions/test_runner.py::test_run_from_interaction_uses_the_same_runner`;
  - `tests/shades/test_brain_actions.py::test_opt_out_asked_to_the_shade_is_effective`.
- [x] A shade sees and calls only the `READ` / `LOW` actions allowed for its
  requester:
  - `test_spec_registry.py::test_available_for_follows_the_requester_permissions`;
  - `test_brain_actions.py::test_only_low_risk_actions_are_offered`;
  - `::test_read_only_turn_gets_no_write_tool`.
- [x] No action refused by Discord is reported as done:
  - `test_runner.py::test_a_failure_is_never_reported_as_done`;
  - `test_brain_actions.py::test_a_failed_action_reaches_the_model_before_it_writes`.
- [x] `action_runs` is filled for every run, refusals included:
  - `test_runner.py::test_ok_and_audited`;
  - `::test_validation_errors_are_returned_not_raised`;
  - `::test_module_inactive_unknown_action_and_shade_ceiling`.
- [x] "Arrête de lire mes messages" → opt-out effective; "efface ce que tu
  sais sur moi" → confirmation button:
  - `test_brain_actions.py::test_opt_out_asked_to_the_shade_is_effective`;
  - `::test_erase_asked_to_the_shade_posts_the_confirmation_button`.
- [x] `pytest` green (except the pre-existing failure).

## API exposée

- **`actions/spec.py`:**
  - `Risk(IntEnum)`: `READ=0`, `LOW=1`, `MEDIUM=2`, `HIGH=3`, `CRITICAL=4`.
  - `ActionSpec(id, module, params, risk, member_perms=(), bot_perms=(), scope="guild", targets=(), describe_key="", undo=None, sensitivity=None, surfaces=ALL_SURFACES, initiative=False, keywords=(), timeout_s=10.0, handler=None)`,
    with `.writes` (`risk > READ`).
  - `Actor(surface, member=None, user_id=None)`, with `.id` and `.group`.
    `surface` is one of `slash`, `button`, `shade`, `dashboard`, `system`;
    `group` is one of `human`, `shade`, `dashboard`, `system`.
  - `ActionContext(bot, guild, channel, actor, via_shade=None, request_text=None, turn_id=None, read_only=False, simulation=False, chunks=(), origin=None, extras={})`,
    with `.initiative`.
  - `ActionResult(status, reason=None, reason_vars={}, done={}, data={}, human_key=None, human_vars={}, action_id="", risk=None, manipulation=False)`,
    plus `.ok`, `.reason_code`, `ActionResult.refused(code, **vars)` and
    `ActionResult.failed(code, **vars)`.
  - `NoParams`.
- **`actions/registry.py`:**
  - `@action(id, *, module, params, risk, member_perms=(), bot_perms=(), scope="guild", targets=(), describe_key="", undo=None, sensitivity=None, surfaces=…, initiative=False, keywords=(), timeout_s=10.0)`;
  - `register(spec)`, `get(id)`, `all_specs()`, `load()`;
  - `available_for(ctx, *, max_risk) -> list[ActionSpec]`;
  - `select_relevant(specs, message, k)`;
  - `ACTION_MODULES` (explicit list: add yours), `DuplicateAction`.
- **`actions/guard.py`:** `module_state(ctx, module) -> "active" | "simulation" | None`,
  `check_static(spec, ctx)`, `check_params(spec, ctx, params)`,
  `check(spec, ctx, params)`. Each returns a refusal `ActionResult` or None.
- **`actions/policy.py`:** `SHADES_MAX_RISK = Risk.LOW`,
  `max_risk_for(group)`, `decide(spec, ctx)` (P2-01 replaces it).
- **`actions/runner.py`:** `await run(action_id, ctx, raw_params=None) -> ActionResult`
  (never raises), `describe(spec, params)`.
- **`actions/adapters/ai_tools.py`:**
  - `tool_name(id)` (`.` → `__`), `action_id_of(name)`;
  - `schema_of(spec)`, `to_tool(spec) -> ToolSpec`;
  - `tools_for(ctx, *, message="", k=8)`;
  - `await handle_calls(calls, ctx, *, result_visible=None, on_result=None, offered=None) -> list[LLMMessage]`;
  - `result_payload(result, reserved=False)`;
  - `MAX_TOOLS = 8`, `MAX_CALLS_PER_STEP = 4`.
- **`actions/adapters/slash.py`** (also `actions.run_from_interaction`):
  `await run_from_interaction(interaction, action_id, **params) -> ActionResult`,
  `context_from_interaction(interaction)`, `result_view(result, locale)`.
- **`shades/native_actions.py`:**
  - `TURN_STATE = "shade_turn"`;
  - `TurnState(request_message_id, last_message_id, record_attempt, guard_manipulation, locale, done)`;
  - `turn_state(ctx)`, `resolve_emoji(guild, text)`, `is_unicode_emoji(text)`.
- **Actions** (i18n `actions.<module>.<verb>.description`, model text in
  English):

  | Action | Risk | Parameters | Needs |
  |---|---|---|---|
  | `server.info` | READ | none | — |
  | `modules.status` | READ | none | — |
  | `shades.react` | LOW | `emoji`, `message: request\|last` | `add_reactions`, `read_message_history` (channel) |
  | `privacy.opt_out` | LOW | `scope: here\|everywhere` | — |
  | `privacy.erase_my_data` | LOW | none | `send_messages`, `read_message_history` (channel) |
  | `shades.block_user` | LOW | `reason`, no target | `initiative=True` |

- **Table `action_runs`:** `id`, `action_id`, `guild_id`, `channel_id`,
  `actor_id`, `surface`, `via_shade`, `turn_id TEXT`, `risk SMALLINT`,
  `params JSONB`, `status`, `refusal_reason`, `result JSONB`, `undo_of`,
  `created_at`. It is indexed on `(guild_id, created_at)` and `(actor_id)`.
- **Repository `bot.db.actions`:** `insert_run(...)`,
  `recent_runs(guild_id, limit=50)`, `runs_of_turn(turn_id)`.
- **Server log:** `shades.action_run`, from
  `serverlogs/listeners/shades.py::log_action_run(bot, guild, *, action_id, shade, requester_id, channel_id=None, done=None)`.
- **Custom id:** `moddy:shades:erase:<owner>:start`
  (`utils/shades_privacy_views.ErasePromptView`).
- **Where to hook:**
  - spans and telemetry: `ai_tools.handle_calls` or
    `shades_service._Tooling._on_result`;
  - judge and new policy: `runner._run` (`guard.check` then
    `policy.decide`);
  - extra `action_runs` columns: `runner._audit` and `insert_run`.
- **Traps:**
  - `Risk` compares as an int;
  - `ActionContext.origin` is None on human surfaces (no origin check there);
  - a `DynamicItem` button on a posted card needs no view registration (the
    item class is registered by `/preferences`);
  - the prompt prefix stays byte-stable: never list tools in `CODE_RULES`.

## To review (team)

- PLAN §19 q20:
  - `block_user` has no target;
  - `turn_id` is text;
  - `action_runs` has no retention and is not covered by erasure;
  - no rate limit yet.
- The rewritten `CODE_RULES` tools sentence (`shades/prompt.py`) and the
  English action descriptions the model reads (`actions.*.description` in
  `en-US.json`).
- The `actions.reasons.*` wording in the 5 locales.

## Handoff

- **P1-09:** see its brief, §11 Précisions. It covers:
  - where to open the `tool` spans;
  - `turn_id`, which links `action_runs`, LLM calls and the turn;
  - eval cases with the expected tool calls.
- **P2-01:** see its brief, §10 Précisions. It covers:
  - where the judge and policy plug in;
  - the `foreign_param` refusal → confirmation;
  - the `action_runs` columns to add;
  - the rate limit, undo and initiative.
- **P2-02:** migrating a command means:
  - an `@action` in the module's service file;
  - its module added to `ACTION_MODULES`;
  - the command body replaced by `run_from_interaction(...)`;
  - a test that the command goes through the runner.

## Known Issues / Follow-ups

- The pre-existing `test_translate_button` failure.
- `ActionSpec.undo` is declared and unused (the Undo button comes in P2-04).
