# 2026-12-22 — Sanction appeals (MDY-216)

## Done
- New module `sanction_appeals`: `/config` panel, appeal button in the sanction
  DM, multi-step form, forum post, Accept / Refuse, reminders.
- Ban and kick DMs are now sent **before** the action, and deleted if Discord
  refuses it (`services/sanction_service.py`, dashboard path in
  `cogs/moderation_commands.py`).

## Files
See [../features/SANCTION_APPEALS.md](../features/SANCTION_APPEALS.md) → Code,
plus `db/base.py`, `locales/*.json`, `actions/registry.py`,
`services/module_config_actions.py`, `utils/persistent_views.py`,
`cogs/config.py`, `tests/test_sanction_appeals.py`.

## Decisions
- Form like the Manage bot (5 × 5 questions, recap, new appeal after 30 days)
  instead of the issue's "5 questions, one appeal per case".
- Automod appeals are left as they are.

## Known issues / follow-ups
- Message previews (rule 15) **not drawn**: Playwright and Chromium are not
  installed on this machine.
- Not tried on a real Discord server; in particular, that the DM button still
  works once the member is banned.
- The automod's sanction DM is still sent after the ban.
- Backend and dashboard parts of MDY-216 not done.
