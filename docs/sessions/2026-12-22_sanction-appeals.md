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

## Later the same day: the form moved to the website
- The DM button that opened modals is gone; the DM links to
  `moddy.app/appels/<server>/<member>`. A banned member shares no server with
  Moddy, so the modals could not work for them.
- New web tasks `sanction_appeal_state` / `sanction_appeal_submit` on
  `moddy:tasks`; the backend proves the account, the bot keeps the rules.
- Decisions and reminders also go by e-mail; the page shows the decision.
- Parts in `website-backend` (`app/routers/appeals.py`) and `Website`
  (`site/site/appeals.html`, `site/src/pages/appeal-page.ts`).
- Old test DMs with the previous button no longer answer (never released).

## Known issues / follow-ups
- E-mails need Resend configured on the backend in production.
- Message previews (rule 15) **not drawn**: Playwright and Chromium are not
  installed on this machine.
- Not tried with a real Discord sign-in on the appeal page yet.
- The automod's sanction DM is still sent after the ban.
