# Surveillance (MDY-198) — bot

## Done
New `surveillance` module: `/surveillance` commands, setup card, forum posts or
role ping on server logs, sweeper with end of duration and purge, `/config`
panel, actions, config schema, four server log events, i18n, privacy registry,
tests (`tests/test_surveillance.py`). See `docs/features/SURVEILLANCE.md`.

## Decisions
- Mode, ping and actions are chosen per surveillance, not per server.
- The purge is done by the bot (only it can delete the forum post), not by the
  backend as MDY-235 described.
- Watching needs a higher role than the target; Moddy's role does not matter.
- MDY-255 (GDPR analysis) is trashed in Linear and was not waited for.

## Follow-ups
- No module icon yet: Material Symbols `visibility` proposed.
- The privacy export reveals a surveillance to its target: to be decided.

## Icon

Module icon added afterwards: `visibility` / `visibility_dark` (`utils/emojis.py`, `SURVEILLANCE`), on the module, the config panel, the setup, opening and list cards.

## Follow-up: no more "Everything else"

The catch-all action hid ~140 log events behind one choice. It is replaced by 12
named actions (22 in total, a select holds 25). A test fails when a new log event
has no action. "Cases and reports" has no icon (nothing means exactly that).
