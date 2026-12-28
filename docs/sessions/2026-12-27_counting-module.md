# Counting module (MDY-244)

## Done

- New `counting` module: a channel where members count in turn, leaderboard
  (`/counting`), milestone roles, `/config` panel, dashboard page.
- Actions `counting.show`, `counting.set_count`, generic config actions.
- Tables `counting_state`, `counting_scores`, classified for `/privacy`.
- Texts in 5 locales, command name in 32.

## Decisions

- The game is Manage's "Infini", as asked: a right number is posted again by
  Moddy and the message deleted, everything else is deleted, the count is never
  reset. A first version had a reset, a record and reactions: removed.
- Deleted messages are muted in the server logs.
- Importing Manage data: the count is typed in `/config`; scores per member are
  not imported.
- Module icon: `NUMBERS` (Material `123`). Every hundredth number: `TROPHY`.

## Follow-ups

- Icons Manage has and Moddy does not: a dot before each number (Material
  `fiber_manual_record`) and the three podium medals (`counter_1` to `_3`).

See `docs/features/COUNTING.md`.
