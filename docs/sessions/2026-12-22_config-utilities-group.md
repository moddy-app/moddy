# 2026-12-22 — "Utilities" group in /config

## What was done

Voice transcription, AI detector, translate button and music links now share one
"Utilities" line in the `/config` menu. It opens a screen listing them with
their state and a dropdown to open each one.

- `modules/module_manager.py`: `ModuleBase.CONFIG_GROUP`, exposed as `group` by
  `get_available_modules()`; set on the four modules.
- `cogs/config.py`: group entry, `ConfigGroupView` (persistent dynamic items),
  `open_module_config()` extracted from the main dropdown and shared.
- `modules/configs/_common.py`: `open_parent_config()` (Back), group in `crumb()`.
- 5 locales, `docs/guides/MODULE_SYSTEM.md`, `tests/test_config_groups.py`.

## Decisions

- Display only: ids, stored configs, states, actions and the dashboard contract
  are untouched, so there is nothing to migrate.
- Panels already open keep working: the old menu values are still module ids.

## Known issues / follow-ups

- The group icon (`utilities` + `utilities_dark`, Material `home_repair_service`)
  was added afterwards, once uploaded.
- Welcome and role modules could be grouped the same way; not done on purpose.
