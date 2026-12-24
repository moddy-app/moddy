# 2026-12-15 — Force-pause AltGuard on Moddy (temporary)

> Lifted on 2026-12-22: see [2026-12-22_reenable-altguard-module.md](2026-12-22_reenable-altguard-module.md).

## Context

Discord flagged the AltGuard mini-bot app "for abusive behavior" and removed it
from the App Directory; an appeal was sent. As a precaution, AltGuard is paused
on Moddy (the main bot) while the appeal runs. The AltGuard mini-bot keeps
running it, as asked.

A first version pulled the module from Moddy's registration. It was replaced
the same day by a forced pause, so `/config` still shows the panel (disabled,
with a notice) and every guild resumes exactly as it was.

## What changed

- `modules/module_manager.py`:
  - `FORCED_PAUSE_BY_APP` (`{MODDY_APP: {"altguard"}}`), `is_force_paused(module_id, app)`,
    `app_of(client)`.
  - `ModuleBase.apply_state()` (every load path goes through it) forces
    `enabled = False` when `is_force_paused`; the stored `state` is not changed.
  - `ModuleBase.is_force_paused` property.
  - `set_module_state()` refuses with `force_paused` (Manage menu, dashboard,
    `<module>.set_state` actions → `config_unavailable`).
- `modules/configs/altguard_config.py`: under a force-paused app the panel shows
  a notice (title, one sentence, link to the support server) at the top, the
  four selects are disabled, Save/Cancel/Manage are not offered, Back stays.
  `interaction_check` refuses everything but Back on an old panel message
  (restarted shell) with the same notice.
- `utils/altguard_views.py`: verification panels Moddy posted earlier answer the
  `modules.altguard.errors.suspended` card (button and consent modal): no
  consent, no token, nothing sent to the AltGuard service. Mini-bot panels are
  unaffected (their interactions reach the mini-bot).
- `modules/altguard.py`: `on_external_config_change` leaves the panel, the
  channels and the service alone while force-paused (a dashboard save would
  otherwise delete the posted panel).
- Dashboard changes refused bot-side (the backend was left as is): the
  dashboard writes straight to the database, so
  `ModuleManager._hold_force_paused` keeps the config first seen in the process
  (startup load) and, when a later reload (`reload_module` for a module event,
  `load_guild_modules` for a whole-guild invalidation) finds a different
  Moddy-run config — edit, first setup or deletion — writes the snapshot back
  and answers `{"ok": false, "error": "force_paused", "reverted": true}`.
  A config run by another app (the mini-bot) moves freely and the snapshot
  follows it. Limit: a guild first loaded after a dashboard write (joined
  after startup and never loaded) takes that write as its snapshot.
- `cogs/altguard.py`: `/altguard verify|unverify` answers that AltGuard is
  paused on Moddy.
- `services/module_transfer.py`: a transfer to an app where the module is
  force-paused is refused (`force_paused`), so no server loses a running gate
  by moving it to Moddy.
- `locales/*.json` (5 locales): `modules.altguard.config.force_paused.*`,
  `modules.altguard.errors.suspended.*`, `minibots.transfer.reasons.force_paused`.
- Tests: `tests/test_altguard_suspended.py`. `tests/test_altguard.py` and
  `tests/test_altguard_minibot.py` empty `FORCED_PAUSE_BY_APP`, since they cover
  the gate itself.

## Effects through existing code paths

- No gate on joins (`cogs/module_events.py` checks `enabled`), no membership
  events or resync sent to the service (`cogs/altguard.py::_module`), verdicts
  for Moddy-run guilds ignored.
- Auto Role (Moddy-run gate): the instance is disabled, so roles are no longer
  held back. Mini-bot-run gates: unchanged (foreign-gate path).

## Known issues / follow-ups

- Members already wearing the unverified role in a Moddy-run gate stay there
  and cannot verify; admins must remove the role or handle them by hand. No bulk
  role removal was done (outward-facing, at scale).
- Lift the pause: remove `"altguard"` from `FORCED_PAUSE_BY_APP`.
- Unrelated, pre-existing: `tests/test_translate_button.py::TestDefaultEnabled::
  test_runs_where_nothing_is_stored_and_can_be_paused` fails with or without
  this change.
