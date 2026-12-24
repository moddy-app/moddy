# Mass actions (MDY-186)

## Done
- `/mass add-role`, `remove-role`, `unban-all`, `ban` and `kick`, with a private
  preview, a live checklist, a Stop button and a result. See
  [MASS_ACTIONS.md](../features/MASS_ACTIONS.md).
- Checklist icons and guide taken from moddy-app/moddy#462, in brighter colours (blue,
  green, red; grey unchanged), renamed `step_*`.
- The preview tool draws the emojis Moddy uploads itself.

## Decisions
- Roles: Manage Roles, except giving a role with staff permissions. That, bans, unbans and kicks:
  the server owner only (asked by the owner after the first deployment).
- Everything under `/mass`, and one identical preview card for every action (asked by the owner).
- Confirmed targets are stored, so a restart continues the same list instead of computing a
  new one. A lease prevents two processes from running it during a deployment.
- Ban and kick by list only; no mass mute.
- One log entry for role changes and `/mass unban-all`; individual entries for bans and kicks.
- No icon on the "Stopped" result: none clearly fits.

- Icon rule made stricter (`CLAUDE.md`, rule 3) after `groups` was used on the preview without
  telling the owner: an icon that does not fit is not used, and a Material icon is proposed by
  name. The preview tool lists the icons drawn; rule 5 and DESIGN.md no longer force an icon.

## Checks
- `tests/test_mass_actions.py`; the repository was also run once by hand against PostgreSQL 16
  (300,000 targets).
- Not run against the real Discord API: the actual speed of role changes is unknown.

## Follow-ups
- moddy-app/moddy#462 brings the same `utils/step_icons.py`, `utils/app_emojis.py` and
  `STEP_CHECKLIST.md`, with `soft_*` icons: whichever merges second has a small conflict;
  keep the `step_*` names.
- `tests/test_translate_button.py::TestDefaultEnabled` already failed on `main`.

## Fixed after the first deployment
`/mass` did not appear on the dev bot: one f-string in `utils/mass_action_views.py` reused its own
quotes, which only Python 3.12+ accepts. The tests had run on 3.13. The cog did not load, and the
persistent view registry fell back to the classes already imported. Everything was run again on
3.11, and `tests/test_python_version.py` now refuses such f-strings on any newer Python.
