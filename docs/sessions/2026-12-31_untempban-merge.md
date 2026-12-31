# 2026-12-31 — Merge of /untempban into main (MDY-176)

## Done

- Merged `feature/temp-bans` (PR #466) into main. Text commands are now derived
  from the slash ones: the hand-written `!untempban` was dropped, `/untempban`
  moved as is and `untempban` is no longer an alias of `/unban`.
- New `UserRef` parameter type: a one-word user in text, with slash autocomplete.
- Fix: a temporary ban on top of a stale permanent sanction (unban Moddy never
  saw) was never lifted (`sanction_service.drop_stale_bans`).

## Files

`cogs/moderation_commands.py`, `cogs/text_moderation.py`,
`services/sanction_service.py`, `services/appeal_service.py`,
`modules/automod_ai.py`, `actions/adapters/text/parser.py`,
`moddy/app_commands.py`, `core/textcmd/parsing.py`,
`utils/text_moderation_views.py`, tests, docs.

## Follow-ups

- Undoing an automod sanction (appeal, team labelling) still unbans without
  checking for another active ban (`utils/sanction_reversal.py`).
- An unban Discord refuses at expiry is not retried.
