# Session: Shades P1-02 — `shades` module and data

**Date:** 2026-12-08
**Agent:** Claude Code (model actually used: Opus 5.5 for the whole session —
the Sonnet sub-agent launched for the translations failed to start, model not
available in this environment, so the main session wrote them)
**Brief:** [docs/features/shades/sessions/P1-02-module-donnees.md](../features/shades/sessions/P1-02-module-donnees.md)
**Branch:** `shades`

## Summary

Shades exists in Moddy as a server module: `shades` in `/config` (paused by
default, active / simulation / paused from *Manage*), only where
`shades.is_available(guild_id)` is true (`SHADES_ENABLED` + `SHADES_GUILD_IDS`)
and never in a mini-bot. Part 1 config schema (Pydantic, unknown keys kept),
minimal persistent panel (ignored / blind / confidential channels), the part 1
tables + `shade_guild_suspensions`, the `bot.db.shades` repository, i18n in
the 5 locales and the backend / dashboard contract. No conversational
behaviour yet.

## Changes Made

New:
- `shades/__init__.py` — `is_available(guild_id)`, the single availability check.
- `shades/config.py` — `ShadesConfig` (+ `ShadesChannels`, `ShadesCommanders`),
  `parse_config` (stable error codes), `load_config` (lenient, falls back to
  paused defaults), `default_config`, channel helpers (`perceives`,
  `is_blind`, `is_confidential`, thread → parent).
- `shades/builtin.py` — the built-in shade Moddy (`MODDY_SHADE_ID`, name,
  aliases, `wake_names()`).
- `modules/shades.py` — `ShadesModule` + `get_settings(bot, guild_id)`.
- `modules/configs/shades_config.py` — `ShadesConfigView` (persistent).
- `db/repositories/shades.py` — `ShadesRepository` (`bot.db.shades`).
- `docs/integration/SHADES_INTEGRATION.md`.
- `tests/shades/` — `test_config.py`, `test_module.py`, `test_panel.py`,
  `test_repository.py`, `test_i18n.py` (73 tests + 1 opt-in PostgreSQL test).

Modified:
- `config.py` — `SHADES_ENABLED`, `SHADES_GUILD_IDS`.
- `modules/module_manager.py` — `ModuleBase.available_in(guild_id, app)`
  (default True) and `ModuleManager.is_available()`, used by
  `get_available_modules(guild_id)`, stored / default loads, `save_module_config`,
  `set_module_state`, `reload_module`.
- `cogs/config.py` — lists `get_available_modules(guild_id)`, refuses a stale
  selection of an unavailable module, opens `ShadesConfigView`.
- `db/base.py` — `_init_shades_tables()` (5 tables + indexes), `self.shades`.
- `utils/persistent_views.py` — registers `ShadesConfigView`.
- `locales/*.json` — `modules.shades.*`, `modules.config.errors.module_unavailable`.
- Docs: `CLAUDE.md` (tree, Integration index, module system note),
  `docs/infra/DATABASE.md` (§21), `docs/infra/RAILWAY.md` (switches),
  `docs/guides/MODULE_SYSTEM.md` (§3 septies), `docs/features/shades/PLAN.md`
  (§12, §13 "what is built"), brief criteria, README table.

## Decisions & Rationale

- **Per-guild filter**: one generic hook, `ModuleBase.available_in`, checked
  through `ModuleManager.is_available()` everywhere (list, loads, writes,
  pushes) instead of `if module_id == "shades"` in several places. A failing
  check means unavailable. Shades returns `app == MODDY_APP and
  shades.is_available(guild_id)`, so a mini-bot can never run it even if a
  spec listed it.
- **`ignored` vs `blind`**: `ignored` = not perceived, never answered;
  `blind` = the same and never a source (context, search, memory, summaries).
  Identical at runtime in part 1; both kept for part 2.
- **State absent or unknown = paused** for Shades (`stored_state` override):
  the generic rule (absent / typo = active) would switch the shade on without
  anyone choosing it. The first `/config` save writes `paused`; later saves
  never write the state (a panel left open would otherwise revert a state
  changed from *Manage*), the manager carries the stored one over.
- **Save offered on the first visit**: an empty config (nothing excluded) is
  valid, and saving it is what makes the state manageable.
- **Invalid stored config** → not loaded (`load_config` returns False): the
  shade stays silent; never "defaults, active".
- **Validation**: lists capped at 25 (Discord select limit), ids accepted as
  digit strings (dashboard / JavaScript), `block_permission` must be a
  `discord.Permissions` flag (read lazily so the core stays import-light),
  channels and roles must exist in the guild when the guild is cached.
- **Suspensions**: dedicated `shade_guild_suspensions` table (a suspension
  has no member; one index lookup).
- **`blob_codec` column** on `shade_turns`: `utils/compression.py` requires
  storing the codec with the bytes. The repository compresses
  `input_data` / `output_data` itself.
- **`kind` / `outcome`** checked in the repository, not with a DB `CHECK`
  (adding a value later needs no migration). `source` and `level` keep the
  `CHECK` the brief asked for.
- **Guards in code, not in the model**: `insert_attempt` refuses `play`;
  `add_block` refuses a global block unless `source="team"`;
  `lift_block(..., guild_id=)` never lifts a `team` block.
- **`bot.db.shades` is an attribute**, not a mixin: the brief and P1-05/P1-07
  use `bot.db.shades.<method>`, and a namespace cannot collide with another
  repository's method names.
- **Icon**: the Moddy logo (`MODDY_SQUARE_MIN`) — Shades *is* Moddy as a
  character, so it is the exact icon, not an approximation. No icon missing.
- **`MODULE_ORDER = 95`**, `CONFIG_DELETABLE = True` (owns nothing outside its row).

## Deviations from the plan / brief

- Extra table `shade_guild_suspensions` (allowed by the brief) and extra
  column `shade_turns.blob_codec` — PLAN §13 updated.
- Small extra repository methods for the suspension table
  (`add_guild_suspension`, `active_guild_suspension`, `lift_guild_suspension`)
  and `get_turn` (decompresses the blobs).
- Recorded in PLAN §12 / §13 ("Ce qui est construit (P1-02)").

## Verified / not verified

- **Verified**: the real `ModdyDatabase.connect()` → `_init_tables()` on an
  empty local PostgreSQL 17 (run twice: idempotent), indexes present, every
  repository method (`SHADES_TEST_DATABASE_URL=… pytest tests/shades/test_repository.py`).
- **Not verified**: nothing was tried on Discord (panel rendering, ChannelSelect
  defaults, the Manage flow) — covered by tests on a fake bot only. Not run on
  the Railway database.
- The dashboard cannot read `SHADES_GUILD_IDS`: it must keep its own list or
  hide Shades (noted in SHADES_INTEGRATION.md).

## Tests

- `tests/shades/`: 73 passed, 1 skipped without a database (the PostgreSQL
  test, run locally and green).
- `tests/test_persistent_views.py`: 536 passed (5 new cases for `ShadesConfigView`).
- Full suite: 4634 passed, 2 skipped, **1 failed — pre-existing**, unrelated
  and also on `main`:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  (module made opt-in in #426, test not updated).

## Criteria (brief §7)

- [x] Module activated / paused / simulation from `/config` on a test server,
  nowhere else — `tests/shades/test_module.py` (`TestAvailability`,
  `test_save_keeps_unknown_keys_and_first_state`), `test_panel.py`; not tried on Discord.
- [x] 4 tables (+ suspensions) with indexes; `bot.db.shades` wired —
  `test_tables_and_repository_on_postgres`, `test_shades_repository_is_a_namespace_not_a_mixin`.
- [x] Persistent panel, full i18n, no `discord.Embed`, no approximate icon —
  `tests/test_persistent_views.py`, `tests/shades/test_i18n.py`.
- [x] `SHADES_INTEGRATION.md` created.
- [x] `python3 -m pytest -q` and persistent views green (except the pre-existing failure above).

## Known Issues / Follow-ups

- Pre-existing `test_translate_button` failure (see above), out of scope.
- PLAN §19 question 3 (meaning of `commanders.mode = "roles"`) still open; the
  key is stored, nothing reads it.
- Changing `SHADES_ENABLED` / `SHADES_GUILD_IDS` needs a restart (read at startup).

## Handoff (P1-03)

- **Is Shades on here?** `shades.is_available(guild_id)` — the only check, never
  re-implement it.
- **Config on the hot path, no SQL**: `settings = await
  modules.shades.get_settings(bot, guild_id)` → `ShadesConfig` or `None`
  (unavailable, not configured, paused, invalid). It reads the module
  manager's cached instance; the DB is read only when the guild cache is cold.
  Simulation still returns settings (the shade talks, acts on nothing): check
  `module.is_simulation` via `bot.module_manager.get_module_instance(guild_id, "shades")`
  when the distinction matters.
- **Channels**: `settings.perceives(channel_id, parent_id=thread_parent_id)`
  (False for ignored and blind), `settings.is_blind(...)`,
  `settings.is_confidential(...)`. Pass the parent for threads and forum posts.
- **Cache invalidation hook**: `ShadesModule.invalidate_caches()` (no-op today),
  called on state change and on a dashboard push — hook the Redis buffers there.
- **Identity**: `shades.builtin.MODDY.wake_names()` → `("Moddy",)`; no extra
  alias decided.
- **Repository**: `bot.db.shades` — `insert_turn(...)` (keyword-only, blobs
  compressed for you), `get_turn`, `delete_expired_turns(limit)`, `flag_turn`,
  `active_blocks_for(user_id, guild_id)`, `add_block`, `lift_block`,
  `add_guild_suspension`, `active_guild_suspension`, `lift_guild_suspension`,
  `insert_attempt`, `set_opt_out(user_id, "global" | guild_id)`,
  `clear_opt_out`, `opted_out_scopes(user_id)` (0 = everywhere). These are DB
  reads: the hot path needs the Redis caches planned in P1-06 / P1-07.
- **Tests to reuse**: `tests/shades/test_module.py` (`_manager`, `FakeDB`, the
  `switches` fixture), `test_repository.py` (`RecordingPool`; set
  `SHADES_TEST_DATABASE_URL` to a throwaway database for the real test).
