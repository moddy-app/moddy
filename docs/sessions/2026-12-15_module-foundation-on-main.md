# 2026-12-15 — Module foundation ported from `shades` to `main` (MDY-262)

## What was done

Shades is paused during the Manage migration, but the `shades` branch changed
how a module is written. The common module foundation is now on `main`,
**without anything that activates Shades**:

- **`actions/` framework**: `spec`, `registry`, `guard`, `policy`, `runner`,
  `undo`, `builtin`, `adapters/slash.py`; audit table `action_runs`
  (`db/repositories/actions.py`, `ModdyDatabase._init_action_tables`).
- **Module system**: `modules/config_schema.py`; `ModuleBase.CONFIG_SCHEMA`,
  `config_for_schema`, `after_config_change`, `on_config_deleted`,
  `available_in`; `ModuleManager.is_available` wired into `/config`, loading,
  saves, state changes and dashboard pushes. Schemas for `welcome_channel`,
  `welcome_dm`, `auto_role`, `starboard`, `adaptive_slowmode`, `music_links`,
  `translate_button`, `ai_detector`, `tickets` (+ `TicketsModule.after_config_change`).
- **Module actions**: `services/reminder_actions.py`,
  `transcription_actions.py`, `translate_actions.py`, `ticket_actions.py`,
  `module_config_actions.py`. The commands they back now go through the
  runner with the same answers: `/reminder-add`, `/reminders`, `/translate`
  + Translate menu, Transcribe menu (audio) + module button, ticket panel,
  `/ticket close|add|claim`.
- 111 i18n keys × 5 locales (`actions.*`, `modules.config.errors.module_unavailable`).
- Tests: `tests/actions/` (139 tests).
- Docs: `docs/guides/ACTIONS.md` (adapted to what exists here),
  `MODULE_SYSTEM.md` § 3 septies → 3 nonies, module feature docs,
  `docs/infra/DATABASE.md` § 21, `CLAUDE.md` (structure, rule 14, index,
  "New Server Module").

## Not ported (stays on `shades`)

`shades/`, `modules/shades.py`, `modules/configs/shades_*`, `utils/shades_*`,
`shade_*` tables, `gateway/llm`, `gateway/guard`, `actions/judge.py`,
`actions/adapters/ai_tools.py`, `serverlogs/listeners/shades.py`, the
`shade_decisions` automod switch, `bot_customization` "managed by a shade".
Also left there: server actions (`services/server_actions*`), moderation
actions and `automod.review_message`: shade-only surface, and they depend on
`shades.safety` / `shades.confidentiality`.

## Decisions

- **Fail-closed stubs instead of Shades imports.** Where the ported code
  reached into Shades, the path is only reachable from the shade surface, so
  on `main` it refuses: a shade write that needs the judge →
  `judge_unavailable`; a `FREE_TEXT` a shade writes → `config_text_refused`;
  a shade transcription → `transcription.errors.unavailable`. The Shades
  server logs (`shades.action_run`, `module_configured`, `action_undone`,
  approvals) are dropped; the `action_runs` row is still written.
- The tests that used the shade surface for config actions now run on the
  slash surface (`config_fakes.ctx_for` default), plus dedicated tests that
  prove a shade is refused without the judge / moderation.
- `action_runs` schema is identical to `shades` (judge / pending / snapshot
  columns included) so merging `main` back into `shades` changes no table.

## Follow-ups

- **Merge `main` into `shades`**: add/add conflicts on `actions/runner.py`,
  `actions/undo.py`, `actions/registry.py`, `services/module_config_actions.py`,
  `services/transcription_actions.py`, `db/repositories/actions.py`,
  `db/base.py`, the tests in `tests/actions/` and the docs: take the `shades`
  side (it is the full version of what is here).
- `action_runs` has **no retention**: every translation, reminder,
  transcription and ticket opening adds a row. Decide a purge.
- Pre-existing failure, unrelated and also on `shades`:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- MDY-190 (prefix commands) plugs a prefix adapter next to `actions/adapters/slash.py`.
