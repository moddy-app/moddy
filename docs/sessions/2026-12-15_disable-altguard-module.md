# 2026-12-15 — Pull the AltGuard module from Moddy (temporary)

## Context

Discord flagged the AltGuard mini-bot app "for abusive behavior" and removed it
from the App Directory. While the flag is appealed, the AltGuard module is
switched off on Moddy (the main bot) so Moddy takes no risk with the same
feature. The AltGuard mini-bot keeps running it, as asked.

## What changed

- `modules/module_manager.py`: new `DISABLED_MODULES_BY_APP`
  (`{MODDY_APP: {"altguard"}}`) and `is_module_disabled(module_id, app)`.
  `register_module()` skips a module disabled for `self.app`, the same path
  `DISABLED_MODULES` already used (2026-09-17, interserver).
- `utils/altguard_views.py`: `_suspended(interaction)`. A verification panel
  Moddy posted earlier answers with the `modules.altguard.errors.suspended` card,
  both on the button and in the consent modal: no consent, no token, nothing
  sent to the AltGuard service. The mini-bot's panels are unaffected (their
  interactions reach the mini-bot, whose manager is not `moddy`).
- `locales/*.json` (5 locales): `modules.altguard.errors.suspended`.
- Tests: `tests/test_altguard_suspended.py`. `tests/test_altguard.py` and
  `tests/test_altguard_minibot.py` run with the per-app set emptied, since they
  cover the gate itself.

## What happens under Moddy, through existing code paths

- AltGuard disappears from `/config`. Stored configs are left in the DB.
- `cogs/module_events.py` and `cogs/altguard.py` find no module instance: no
  gate on joins, no membership events or hourly resync sent to the service,
  verdicts for Moddy-owned guilds are ignored.
- Auto Role: for a Moddy-owned config, `manager.owns(stored)` is true, so roles
  are no longer held back. For a guild where the mini-bot owns AltGuard, the
  existing foreign-gate path keeps holding roles back until the mini-bot opens
  the gate, as before.
- A transfer of AltGuard from the mini-bot to Moddy is refused
  (`unknown_module`), so no server can move the module onto Moddy meanwhile.

## Known issues / follow-ups

- Members already wearing the unverified role in a Moddy-run gate stay there:
  they cannot verify any more. Server admins have to remove the role or verify
  them by hand. No bulk role removal was done (outward-facing, at scale).
- Re-enable: remove `"altguard"` from `DISABLED_MODULES_BY_APP`.
- Unrelated, pre-existing: `tests/test_translate_button.py::TestDefaultEnabled::
  test_runs_where_nothing_is_stored_and_can_be_paused` fails on this branch
  with or without this change.
