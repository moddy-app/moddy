# Levels module (MDY-238)

## Summary
New **Levels** module: XP from seven configurable sources, levels, reward roles,
optional inactivity loss, a picture for `/level` that servers can customize, and
level-ups announced by message, DM and/or reaction. A brand-new design, not a port
of another bot.

## Changes Made
- `activity/`, `cogs/activity.py`, `db/repositories/activity.py`: shared activity events.
- `levels/`, `modules/levels.py`, `modules/configs/levels_config.py`, `cogs/levels.py`,
  `services/levels_actions.py`, `utils/levels_views.py`, `db/repositories/levels.py`.
- `assets/emojis/levels/`: four level-up reactions (SVG + PNG).
- Emissions in the starboard and the bump listener; `services/altguard_invites.py`
  now gives the same answer to two features asking about one join.
- 5 locales, 32 command locales, tests, docs.

## Decisions & Rationale
- **Two modules (Levels, Economy), one event layer**, so sources and anti-farming
  rules exist once.
- **Only XP is stored**: the curve can never disagree with a stored level.
- **Reaction emojis uploaded by Moddy itself**: the option works without a manual step.
- **Card background stored in the database**: Discord links expire.

## Checks
- Full test suite; both repositories and the cogs also run against PostgreSQL 16 and a
  real `commands.Bot` (not logged in). Never run on Discord itself.

## Known Issues / follow-ups
- A module icon is missing (white + `_dark`).
- Bumps handled by the mini-bot give no XP.
- Dashboard page, Economy (MDY-237), import from Manage: not done.
- `tests/test_translate_button.py::TestDefaultEnabled` already failed before this work.
