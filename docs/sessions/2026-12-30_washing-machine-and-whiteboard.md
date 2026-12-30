# 2026-12-30 — Washing machine and whiteboard

## Done
Two developer tools, asked by Jules:
- `devtools/wash` ([guide](../guides/WASHING_MACHINE.md)): random people torture a
  module of the real bot and every fault is reported with its replay command.
- `devtools/board` ([guide](../guides/WHITEBOARD.md)): every screen of a module on one
  page, linked by its buttons. Tickets has one.
- `devtools/fakediscord`: what both run on (REST, gateway, permissions and payload
  rules of Discord, a clock that jumps, a throwaway PostgreSQL).
- `devtools/preview` marks controls with their `custom_id` (`data-cid`), no visible change.

## Bugs found in the bot, fixed
- Social notifications: after a restart, the "Add a subscription" form was one object
  shared by every server. "Manage" crashed in the same case.
- Adaptive slowmode: Edit did nothing on a channel not saved yet, Remove lost the
  unsaved changes. Both now say to save first (5 locales).
- Durations: a huge number crashed the sanctions, `/lock` and `/reminder-add`.
- Error cards quoting a long typed text were refused by Discord (4000 characters).
- `/regex` on a text made of spaces was refused by Discord.
- Double clicks (modmail picker, mass action preview) and channels deleted meanwhile
  (ticket answer, archive, logs of a thread) were reported as bugs.

Tests: `tests/test_washing_machine_finds.py`, `tests/test_fake_discord.py`.

## Decisions
- Python, not TypeScript: the point is to run the real code of the bot.
- The network is replaced at `aiohttp`'s level, so discord.py runs unmodified.
- No hand-written expectations per button: every click must produce something visible,
  and the permissions already declared by the `@action`s are checked.
- The tests that start the bot are skipped without PostgreSQL.

## Known limits
See the end of both guides. The real Discord stays to be tried by hand.
