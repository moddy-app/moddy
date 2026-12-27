# Appeals on the case screens (MDY-192)

## Done
- `/cases`, `!case`, `/mycases` and `/mod case view` show an "Appeal" section. Before, an
  appeal was an empty comment there, and `/mycases` said nothing.
- `/mycases` has a button to the appeal page, also to send a first appeal.
- Case lists show the latest appeal and filter on it.
- Staff case view: stray `-#` removed before "Permanent".

## Files
`utils/case_appeals.py` (new), `utils/cases_views.py`, `staff/commands/mod/case/_shared.py`,
`db/repositories/{moderation,sanction_appeals}.py`, `services/sanction_appeal_service.py`,
`utils/moderation_cases.py`, 5 locales, `tests/test_case_appeals.py`.

## Decisions
- One section for automod and server appeals: moderators read one case, not two systems.
- The member sees the reason of a refusal (already on their appeal page), never who decided,
  nor the internal note of an automod reviewer.
- The events stay `comment` events (no enum migration); the screens recognise `payload.kind`.

## Checked
SQL on a real Postgres with the bot's schema; screens drawn with the preview tool.
Not tried on a real Discord server.
