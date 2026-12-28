# Giveaways module (MDY-243)

## Done

- New `giveaways` module: `/giveaway create|end|reroll|pause|resume|delete|list`,
  Enter button, conditions, draw after a restart, winners message and DM,
  `/config` panel (manager roles, DM to winners).
- Actions `giveaways.*`, generic config actions.
- Tables `giveaways`, `giveaway_entries`, `giveaway_messages`, classified for
  `/privacy`.
- Texts in 5 locales, command names in 32.

## Decisions

- Conditions "like Manage": Manage's list, plus time on the server.
- Commands rather than Manage's panel: the ticket names them.
- Manager roles in the module config, on top of Manage Server.
- A second click leaves, as on Manage.
- Manage giveaways are not imported: running ones finish on Manage.
- Icons: `GIFT` for giveaways, `TROPHY` for winners.

## Follow-ups

- Dashboard and backend screens.
- Editing a running giveaway (Manage can; not done).
- Not tried on Discord yet.

See `docs/features/GIVEAWAYS.md`.
