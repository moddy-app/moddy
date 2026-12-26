# New Moddy badges

## Done
- New application emojis for the "Moddy" line of `/user`: verification, User, Partner,
  Contributor, Max, Bughunter, ManageLegacy. The check mark next to names is unchanged.
- `/manage badge` opens a panel with a menu of every badge (selection = what the user has),
  plus an organisation editor for verified members. Staff badges stay automatic.
- New attributes: `USER`, `MANAGE_LEGACY`. Max keeps the `PREMIUM` attribute.

## Files
`utils/emojis.py`, `cogs/user.py`, `staff/commands/manage/badge.py`, `utils/persistent_views.py`,
`locales/*.json`, `docs/guides/EMOJIS.md`, `docs/guides/STAFF_SYSTEM.md`,
`tests/test_staff_badge_command.py`.

## Decisions / follow-ups
- The old `BLACKLISTED` badge had no new picture: it is no longer shown.
- `USER` and `MANAGE_LEGACY` are given by hand; nothing grants them automatically.
- Max is not yet given automatically to subscribers.
