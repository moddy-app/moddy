# Session: Shades P2-03 — module configuration by a shade

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (the brief asks for Sonnet; this side
session ran on Opus), started from the session that runs the Shades sessions
in order. No sub-agents.
**Brief:** [docs/features/shades/sessions/P2-03-configuration-modules.md](../features/shades/sessions/P2-03-configuration-modules.md)
**Branch:** `shades`

## Summary

A module can now declare `CONFIG_SCHEMA`, a Pydantic model of the JSON stored
in `guilds.data.modules.<id>`. Every module that has one and is listed in
`services/module_config_actions.CONFIGURABLE` gets three generic actions:

- `<module>.get_config` (`READ`, `sensitivity="manage_guild"`): state,
  supported states, a compacted view of the config (long texts shortened,
  ≤ 1000 chars) and the writable fields;
- `<module>.configure`: a **partial patch** generated from the schema;
- `<module>.set_state`: `active` / `paused` / `simulation`, like the `/config`
  Manage menu.

A shade can now do "Moddy, active la bienvenue dans #accueil avec ce message :
Bienvenue {user} sur {server} !" — the welcome module is configured and
reloaded exactly as a `/config` save would, the run is traced in
`action_runs` with a before / after snapshot, the shade says a one-line
summary of the diff, and the detailed diff goes to the server logs
(`shades.module_configured`).

Eight modules have a schema: `welcome_channel`, `welcome_dm`, `auto_role`,
`starboard`, `adaptive_slowmode`, `music_links`, `translate_button`,
`ai_detector`. Every other module stays read-only for the shades
(`modules.status` still lists them).

`configure` runs, in order: stored config (database outage → `failed`,
never "not configured") → owned by Moddy (else `config_foreign_app`) →
patch applied (lists of entries merged by `id`, `remove: true` deletes; maps
merged by key, `null` deletes; other fields replaced) → module normalization
(`config_for_schema`, e.g. a new welcome entry gets its `wm_…` id) → schema
validation (`config_invalid` + every field error) → output moderation of every
**new** member-facing text a shade wrote (P1-06 `check_output`, fail closed)
→ diff (nothing changed → `config_no_change`) → **every** missing bot
permission for the new config at once (`config_bot_perms`, same analysis as
`/config`) → `ModuleManager.save_module_config` (the module's
`validate_config` stays the final authority; refusal → `config_rejected`).

## Files

New:
- `modules/config_schema.py` — pure: field markers (`READ_ONLY`, `FREE_TEXT`,
  `AUTO_ACTOR`, `AUTO_NOW`), `patch_model`, `apply_patch`, `validate`,
  `diff`, `change_lines`, `summary`, `compact`, `new_free_texts`, `set_path`,
  `snapshot`.
- `services/module_config_actions.py` — `CONFIGURABLE`, the three handlers,
  `missing_permissions`, registration (one broken module costs its actions
  only).
- `tests/actions/config_fakes.py`, `tests/actions/test_module_config_actions.py`
  (~50 tests, real `ModuleManager` and real module classes),
  `tests/shades/test_brain_module_config.py` (the §7 criterion in a real
  shade turn + the approval path).

Modified:
- `modules/module_manager.py` — `ModuleBase.CONFIG_SCHEMA = None`,
  `config_for_schema(stored)`.
- The 8 modules — their schema (+ `config_for_schema` where the stored shape
  needs normalizing: welcome legacy migration, `normalize_config`).
- `actions/spec.py` — `ActionResult.snapshot`.
- `actions/runner.py` — snapshot kept only on `ok`, written by `_audit` /
  `_finish` (also on a resumed run).
- `actions/registry.py` — `services.module_config_actions` in `ACTION_MODULES`.
- `actions/adapters/ai_tools.py` — `$ref` inlined in tool schemas (nested
  patch models), `$defs` dropped.
- `db/base.py`, `db/repositories/actions.py` — `action_runs.snapshot JSONB`
  (`ADD COLUMN IF NOT EXISTS`), `insert_run` / `finish_run(snapshot=)`.
- `serverlogs/registry.py`, `serverlogs/listeners/shades.py` —
  `shades.module_configured` + `log_module_configured`.
- `shades/eval/memdb.py` (`finish_run(snapshot=)`), `shades/eval/actions.py`
  (`always_offer=True` on the eval actions: 24 new tools pushed them out of
  the 8 offered ones, same fix as P2-02).
- `locales/*.json` (5 locales) — descriptions, human lines, `config_*`
  reasons, log title / event / fields.
- Docs: `docs/guides/ACTIONS.md`, `docs/guides/MODULE_SYSTEM.md` (§ 3 octies),
  `docs/infra/DATABASE.md`, `docs/integration/SHADES_INTEGRATION.md`,
  `docs/features/LOGS.md`, the six feature docs of the configurable modules
  that have one, `docs/features/shades/PLAN.md` (§6.4 progress, §16, §19 q24),
  `docs/features/shades/README.md`, P2-04 brief Précisions, `CLAUDE.md`.

## Decisions (most restrictive reading, PLAN §19 q24)

- **Rights = `/config`**: Manage Server, nothing more, nothing stricter. A
  member without it gets an approval request (P2-01 delegation).
- **Risk**: `configure` / `set_state` `MEDIUM`; `auto_role` `HIGH` and always
  confirmed (it hands roles to every newcomer — a permission change, P2-02
  Précisions).
- **`ai_detector.openai_check` read-only** for shades: sending members' images
  to OpenAI is a consent a human gives in `/config`.
- **Shade-written texts moderated**; moderation down → refused; a cleaned text
  (mass mention, link, personal data) is saved cleaned and the model is told.
  Texts already stored are not re-moderated.
- **Patch semantics**: entries merged by `id` (entries the model did not cite
  are kept — a model that only read a truncated summary cannot wipe a
  message); `null` = unchanged; pausing goes through `set_state`.
- **All bot permission gaps refused at once**, including a channel the patch
  does not touch: `validate_config` would refuse it anyway.
- `module=None` on the actions: a module can be configured before it is
  active (that is what "active la bienvenue" means).
- **`/config` panels not migrated** onto these actions (not asked). Same
  `save_module_config`; equivalence is tested
  (`welcome_channel_config._save_messages` vs `welcome_channel.configure`:
  same stored config, same refusal).
- **`ActionSpec.undo` stays `None`**: P2-04 reads `action_runs.snapshot`.
- No `get_config` for modules without a schema.

## Brocoli channel — recommendation

**Keep it for now. Nothing was deleted.** Shades covers 8 simple modules
(Brocoli also covers automod, tickets, logs…), has no undo yet (P2-04) and
only runs on `SHADES_GUILD_IDS`. Replace it once: schemas for `tickets` /
`logs` / `automod_ai` exist, the "undo" button is there, and Shades leaves
the test servers; decide PLAN §0 point 3 (the backend calls the bot's
actions) at that point. The team decides.

## Tests

- `.venv/bin/python -m pytest -q`: **5296 passed, 2 skipped, 1 failed**. The
  failure is the known, pre-existing, unrelated
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  (fails the same way before this session).
- `tests/test_persistent_views.py` green (no view added).

## §7 checklist

- [x] "Active la bienvenue dans #accueil avec ce message" configures the
  module as `/config` would, with trace and diff —
  `tests/shades/test_brain_module_config.py::test_enable_the_welcome_in_accueil_with_this_message`
  (stored entry, live instance enabled, text moderated, `action_runs` row with
  `via_shade` + snapshot, summary "Changed welcome_channel: messages: 1
  added."); server log diff in `test_module_config_actions.py`; same stored
  config as the panel in the `/config` equivalence test.
- [x] No module without a schema is writable by a shade — `_register` raises
  for a `CONFIGURABLE` entry without `CONFIG_SCHEMA`; test asserts no
  `.configure` / `.set_state` action exists for any module without one.
- [x] Brocoli recommendation written (keep), nothing deleted — above + PLAN
  §19 q24.
- [x] Tests green (except the known pre-existing failure).

## Known issues / follow-ups

- Modules still without a schema: `automod_ai`, `tickets`, `logs`,
  `altguard`, `auto_restore_roles`, `bump_reminder`, `interserver`,
  `member_applications`, `social_notifications`, `voice_transcription`,
  `bot_customization`, `shades`. Rich configs (automod, tickets, logs) need
  their own schema session.
- `starboard` and `adaptive_slowmode` have no feature doc; their schema is
  documented in `MODULE_SYSTEM.md` / `ACTIONS.md` only.
- The pre-existing `test_translate_button` failure is untouched.

## API exposée

- **`modules/module_manager.py`:**
  - `ModuleBase.CONFIG_SCHEMA: Optional[Type[BaseModel]] = None`;
  - `ModuleBase.config_for_schema(stored) -> dict` (defaults + stored keys,
    minus `state` / `app`; override to normalize).
- **`modules/config_schema.py`:**
  - markers `READ_ONLY`, `FREE_TEXT`, `AUTO_ACTOR`, `AUTO_NOW`
    (`json_schema_extra`); types `Snowflake`, `SnowflakeKey`;
  - `KEY = "id"`, `REMOVE = "remove"`, `SNAPSHOT_MAX_BYTES = 64_000`,
    `SNAPSHOT_VERSION = 1`;
  - `field_kind(field) -> "value" | "keyed_list" | "keyed_map"`,
    `writable_fields(schema)`, `patch_model(schema)` (cached);
  - `apply_patch(schema, current, patch, *, actor_id=None, now=None)` (raises
    `PatchError(field, error)`), `is_empty(patch)`,
    `validate(schema, config) -> (dumped | None, errors)`, `errors_of(exc)`;
  - `free_texts`, `new_free_texts(schema, before, after) -> [(path, text)]`,
    `set_path(config, path, value)`;
  - `diff(schema, before, after) -> [change]`, `change_lines(changes)`,
    `summary(module_id, changes)`, `compact(schema, config, budget=1000)`;
  - `snapshot(kind, module_id, before, after) -> {"version", "kind",
    "module", "before", "after"}` (`{"too_large": True, ...}` above 64 KB).
- **`services/module_config_actions.py`:**
  - `Configurable(module_id, import_path, class_name, keywords, risk=MEDIUM,
    always_confirm=False)`, `CONFIGURABLE`, `configurable_ids()`;
  - `StateParams(state)`;
  - `get_config(ctx, module_id)`, `configure(ctx, patch, module_id)`,
    `set_state(ctx, params, module_id)`;
  - `missing_permissions(guild, module_class, config) -> (flat, detail)`.
  - Action ids: `<module>.get_config`, `<module>.configure`,
    `<module>.set_state` (tool names `<module>__configure`, …).
  - `configure` ok result: `data = {"module", "summary", "changes" ≤ 8,
    "note"?}`, `done = {"module", "changed": [fields]}`.
- **`actions/spec.py`:** `ActionResult.snapshot: Optional[dict]` (not
  compared, not repr'd; cleared by the runner on anything not `ok`).
- **`db/repositories/actions.py`:** `insert_run(..., snapshot=None)`,
  `finish_run(..., snapshot=None)`; column `action_runs.snapshot JSONB`.
- **`serverlogs/listeners/shades.py`:** `log_module_configured(bot, guild, *,
  module_id, shade, requester_id, channel_id=None, changes=None)`; event
  `shades.module_configured` (`KIND_UPDATE`).
- **i18n:** `actions.<module>.{get_config,configure,set_state}.description`,
  `actions.module_config.{configure,set_state}.human`,
  `actions.reasons.config_{unavailable,read_only,foreign_app,no_change,invalid,text_refused,bot_perms,rejected,not_configured}`,
  `modules.logs.{events,titles}.shades.module_configured`,
  `modules.logs.fields.{module,changes}`.
- **Traps:**
  - Validate **after** `config_for_schema(merged)`: the module's
    normalization fills ids the schema requires.
  - Moddy-owned configs carry no `app` key after a save.
  - A new tool set pushes keyword-less test actions out of the 8 offered:
    `always_offer=True`.
  - Tool results are capped at 1500 chars: use `compact`, never the raw
    config.
