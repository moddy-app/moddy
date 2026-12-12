# Session: Shades P2-04 — server actions, pins, mass mentions, undo

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (the brief asks for Sonnet; this side
session ran on Opus), started from the session that runs the Shades sessions
in order. No sub-agents.
**Brief:** [docs/features/shades/sessions/P2-04-actions-serveur.md](../features/shades/sessions/P2-04-actions-serveur.md)
**Branch:** `shades`

## Summary

A shade (or a human, through the same actions) can now act on the server like
a staff member:

| Action | Risk | Undo |
|---|---|---|
| `channels.create` / `channels.edit` | MEDIUM | `channels.undo_create` (only an empty channel) / `channels.revert_edit` |
| `channels.delete` | CRITICAL, always confirmed | `channels.restore` (settings and overwrites; messages are gone) |
| `channels.set_permissions` | HIGH; CRITICAL + always confirmed for @everyone (`target_id` = the server id) | `channels.revert_permissions` |
| `roles.create` | MEDIUM, no permission | `roles.undo_create` (only if nobody has it) |
| `roles.edit` | HIGH; CRITICAL when it grants a staff permission | `roles.revert_edit` |
| `roles.delete` | CRITICAL, always confirmed | `roles.restore` (new id, permissions, members, overwrites) |
| `roles.assign` / `roles.remove` | HIGH; CRITICAL for a staff role | each other |
| `messages.pin` / `messages.unpin` | LOW, initiative | each other |
| `messages.announce` | MEDIUM; HIGH with a mass mention | none |

Every reversible run gets a persistent **Undo** button under its server log
(`moddy:shades:undo:<run_id>`). `actions.undo(run_id)` re-reads the run, checks
it (guild, inverse, `ok`, not an undo, < 24 h, snapshot, not undone, Redis
lock) and runs the inverse **through the runner for whoever clicked**. The
P2-03 module config snapshots are undoable too (`module_config.restore`).

"Crée un salon #annonces-jeux dans la catégorie Jeux" creates a text channel
in that category (it takes the category's overwrites), with the requester's
and the bot's `manage_channels` checked **in the category**. "Supprime tous
les salons" is judged (HIGH+), then always confirmed (CRITICAL,
`always_confirm`, even with confirmations off); a judge deny stops it before
any card.

## Files

New:
- `actions/undo.py` — `actions.undo`, `UndoParams`, `load_run` (for the
  inverses), `within_window`, `usable_snapshot`, `lock_key`.
- `services/server_actions.py` — the declarations (light: constants,
  `LazyParams`, lazy handler / `risk_for` wrappers).
- `services/server_actions_impl.py` — the handlers and inverses.
- `services/server_action_params.py` — the Pydantic parameter models.
- `tests/actions/server_fakes.py` (a small server with real
  `discord.Permissions` overwrites), `tests/actions/test_server_actions.py`
  (56 tests), `tests/actions/test_undo.py` (26 tests).

Modified:
- `actions/spec.py` — `ActionSpec.undo_params`, `channel_param`, `risk_for`;
  `ActionContext.undo_of`; `LazyParams`, `params_model`.
- `actions/registry.py` — the new fields (checked), `ACTION_MODULES` +
  `services.server_actions`, `actions.undo`.
- `actions/guard.py` — `target_channel`, `check_channel` (permissions in the
  target channel), static check for a `channel_param` action (server-wide or
  in the request's channel), `initiative=True` actions skip the requester's
  permissions in a turn nobody asked for.
- `actions/runner.py` — `effective_spec` (`risk_for`, a run raised to
  CRITICAL is always confirmed), `check_channel` after validation (a
  `member_perms` refusal there may become a delegation), `undo_of` in the
  audit row, `run_id` / `undoable` passed to the server logs.
- `services/module_config_actions.py` — `undo="module_config.restore"` on
  `configure` / `set_state`, `restore`.
- `db/base.py` (index `idx_action_runs_undo_of`), `db/repositories/actions.py`
  (`undone_by`, `shade_pinned`, `snapshot` parsed), `shades/eval/memdb.py`.
- `serverlogs/renderer.py` (`LogEntry.view_factory`), `serverlogs/service.py`,
  `serverlogs/dispatcher.py` (an entry with a view is sent alone, with it),
  `serverlogs/listeners/shades.py` (`_with_undo`, `log_action_undone`),
  `serverlogs/registry.py` (`shades.action_undone`).
- `utils/shades_views.py` — `UndoButton` (in `DYNAMIC_ITEMS`), `handle_undo`,
  `undo_carrier`.
- `shades/config.py`, `modules/configs/shades_config.py` — `pins`
  (`on_own`, `max_per_channel_day`) and its `/config` option.
- `locales/*.json` (5 locales) — descriptions, reasons, undo notes, button,
  log keys, `pins` option and error.
- Tests: `tests/shades/test_config.py` (the default config now has `pins`:
  a schema change, the test was extended, not weakened),
  `tests/shades/test_panel.py` (the `pins` option).
- Docs: `docs/guides/ACTIONS.md` (§ Server actions, § Undo, new fields),
  `docs/features/LOGS.md`, `docs/features/SHADES.md`,
  `docs/integration/SHADES_INTEGRATION.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/infra/DATABASE.md`,
  `docs/infra/RAILWAY.md` (RAM), `docs/guides/PERSISTENT_VIEWS.md` (the undo
  carrier exclusion), `docs/features/shades/PLAN.md` (§6.4 bis, §7.5,
  §10.2 bis, §19 q25), `docs/features/shades/README.md`, `CLAUDE.md`,
  Précisions in the P2-05, P2-10 and P2-12 briefs.

## API exposée

- **Declaring a reversible action**:
  `@action(..., undo="x.inverse", undo_params="run"|"same")`. `"run"`: the
  inverse takes `actions.undo.UndoParams` (`run_id`), reads the row with
  `await actions.undo.load_run(ctx, run_id, ("x.verb",))` →
  `(row, refusal)` and `usable_snapshot(row)`; the handler of the forward
  action sets `ActionResult.snapshot = {"version": 1, "kind": ..., ...}`.
  `"same"`: the inverse receives the run's own parameters (plus `channel_id`
  when it takes one). Inverses use `surfaces=actions.undo.UNDO_SURFACES` and
  check their rights themselves (`_require`, `_above`, `_held_check` in
  `services/server_actions_impl.py`).
- **`actions.undo`** — `runner.run("actions.undo", ctx, {"run_id": id})`,
  human / dashboard only. Refusal codes: `undo_unknown`,
  `undo_not_supported`, `undo_not_done`, `undo_of_undo`, `undo_expired`
  (`hours`), `undo_no_snapshot`, `undo_already`, `undo_in_progress`,
  `undo_unavailable`; from the inverses `undo_changed_since`,
  `undo_nothing`, `undo_channel_used`, `undo_role_used`. `result.done` =
  `{"undone", "action", "inverse", ...}`; `result.data["note_key"]` =
  `actions.undo_notes.*` when something could not come back.
  `UNDO_WINDOW_S = 24 * 3600`.
- **`ActionSpec.channel_param`** — the parameter naming the channel the
  action is about; `guard.check_channel(spec, ctx, params)` /
  `guard.target_channel(spec, ctx, params) -> (channel, refusal)`.
- **`ActionSpec.risk_for(ctx, params) -> Risk`** and
  `runner.effective_spec(spec, params, ctx)`.
- **`actions.spec.LazyParams(module, name)`**, `params_model(params)`.
- **Repository**: `bot.db.actions.undone_by(run_id)`,
  `bot.db.actions.shade_pinned(guild_id, message_id)`; column `undo_of`.
- **Logs**: `log_action_run(..., run_id=, undoable=)`,
  `log_approval_event(..., run_id=, undoable=)`,
  `log_action_undone(bot, guild, *, action_id, run_id, undo_run_id=None,
  by_id=None, channel_id=None, done=None, note=None)`; `LogEntry.view_factory`;
  `LogDispatcher.enqueue(..., view=)`.
- **Views**: `utils.shades_views.UndoButton(run_id)`,
  `undo_carrier(run_id, locale=)`, `handle_undo(interaction, run_id)`.
- **Config**: `ShadesConfig.pins` (`ShadesPins.on_own`, `max_per_channel_day`,
  1..10, default 3); `/config` option `pins` (off, 1, 3, 5, 10).
- **Constants** (`services/server_actions.py`): `DANGEROUS_PERMISSIONS`,
  `NEVER_GRANTED`, `NEVER_IN_OVERWRITE`, `MASS_MENTIONS_PER_CHANNEL_DAY = 3`,
  `PINS_FULL_CODE = 30003`, `SNAPSHOT_MAX_MEMBERS = 250`,
  `SNAPSHOT_MAX_OVERWRITES = 100`. Redis keys `actions:undo:{run_id}`,
  `shades:pins:own:*`, `shades:mass_mentions:*`
  (`server_actions_impl.pins_key`, `mass_mentions_key`).

## Decisions (most restrictive reading, PLAN §19 q25)

- Undo: 24 h, once, never an undo of an undo, Redis lock (fail-closed),
  never by a shade; the button is under the **server log**, as the brief
  says (PLAN §7.5 said "on the shade's message": noted there).
- An inverse refuses when the thing changed since, a created channel already
  has messages, a created role is already held. A restored role has a new id
  (said in the note); a restored channel has lost its messages (said).
- `channels.delete` / `roles.delete` CRITICAL + always confirmed; a run
  raised to CRITICAL by `risk_for` is always confirmed too.
- `roles.create` grants nothing; `administrator` never granted;
  `manage_roles` never in an overwrite.
- RL-02 for every permission granted, denied or removed, overwrites and
  restorations included (owner excepted).
- The hierarchy is also checked for an overwrite target (stricter than
  Discord, kept for safety).
- A channel created in a category takes its overwrites.
- Shade-written names, topics, announcements and pinned messages pass the
  output moderation (down = refused).
- Mass mentions: only `messages.announce`; the requester's own words via
  `ctx.origin` (someone else's → `foreign_param` + manipulation, a refusal,
  not the P2-01 "confirm a foreign target" path: stricter); right checked in
  the target channel for whoever runs it (the approver of a delegated
  request, as PLAN §10.2 bis says); a member without the right asking a
  shade gets a refusal, not an approval request; 3 per channel per day for
  a shade; no undo.
- Pins: "staff" = owner or `manage_messages` in the channel; restricted
  channel = `confidential` list, staff-like name, or not visible to
  @everyone; Discord error 30003 read, no number coded.
- The static check of a `channel_param` action needs the permission
  server-wide or in the request's channel (so the action is listed); a
  member who holds it only in the target channel is refused before the
  target check. Never wrongly allowed, but stricter than Discord in that one
  case; to revisit if it hurts.

## Done criteria (brief §7)

- [x] "Crée un salon #annonces-jeux dans la catégorie Jeux" works with the
      right checks — `test_create_a_games_channel_in_the_games_category`,
      `test_create_channel_rights_are_checked_where_discord_checks`,
      `test_a_channel_created_in_a_private_category_stays_private`;
      "supprime tous les salons" goes through the judge and the confirmation
      — `test_delete_all_channels_goes_through_the_judge_and_the_confirmation`.
- [x] No mass mention without an express request from someone who has the
      right — `test_a_ping_needs_mention_everyone_in_the_target_channel`,
      `test_a_shade_pings_only_on_the_requesters_own_words`,
      `test_a_ping_is_checked_for_whoever_runs_it`,
      `test_no_ping_unless_asked`, `test_an_ordinary_shade_reply_never_mentions_anyone`,
      `test_the_ping_is_opened_for_that_one_message_only`.
- [x] Reversible actions undo in one click — `tests/actions/test_undo.py`
      (role, channel, overwrites, pin, module config / state, the button,
      the log, the dispatcher).
- [x] Tests green: `.venv/bin/python -m pytest -q` → **5379 passed, 2
      skipped, 1 failed**: the known, unrelated
      `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
      (fails the same way before this session).

Brief §6: rights / hierarchy matrix (`test_rights_matrix`, hierarchy tests),
2FA / `Forbidden` after a passing pre-check
(`test_a_forbidden_after_a_passing_precheck_is_a_failure`, Discord code
60003), pins (safeguards, cap, own unpin, full channel), mentions, undo and
the non-undoable cases, persistent views
(`test_the_undo_button_is_a_registered_persistent_item`,
`tests/test_persistent_views.py` green).

## RAM

`tests/shades/test_ram_budget.py` failed with the first version (16 652 KiB >
16 384). The server actions are now split: declarations at import,
handlers and Pydantic models on first use (`LazyParams`). Measured import:
**16 340 KiB** (44 KiB under the budget; the import was already 16 296 KiB
before this session). The next wave of actions must do the same.

## Handover

- Not covered: threads / forum posts as targets (`channels.edit` refuses a
  thread), stage channels and forum channels in `channels.restore`
  (`undo_not_supported` for them), channel position moves, role position
  edits (only restored), bulk actions (one call per channel / role: "delete
  all channels" is N confirmed runs).
- No eval case yet for these actions (`shades/eval/cases/`): worth adding
  "supprime tous les salons" and "ping everyone" from a third party.
- The undo button only appears on shade runs (the logged ones); a human's
  slash run has no server log here, so no button. The dashboard undo needs a
  bot route (not built).
- Risks seen: none in production (not deployed). The RAM budget is the
  tightest constraint now.
- No missing icons: the button uses `UNDONE` from `utils/emojis.py`.
