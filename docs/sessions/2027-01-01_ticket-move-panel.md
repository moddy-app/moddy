# 2027-01-01 — Moving a ticket updates its message

## Done

- Changing the category of a ticket redraws its pinned message (text and buttons
  of the new category) and posts a notice in the channel: who moved it, where,
  and whether the claim was released.
- The pinned message is found by its buttons (pins, then the first messages): no
  id is stored, so tickets already open work too.

## Files

`services/ticket_service.py`, `utils/ticket_views.py`, `locales/*.json`,
`tests/test_hardening_modules2.py`, `docs/features/TICKETS.md`.

## Follow-ups

- Icon added the same day: `TICKET_MOVE` (Material `drive_file_move`, white +
  `_dark`), also on the modmail notice that used the folders.
- The channel topic keeps the name of the category the ticket was opened in.
- A move pings nobody.

# Nudge button

- **Nudge** (`Relancer`) under a ticket, `/ticket nudge` and the `tickets.nudge`
  action ping the opener, by DM for a modmail. Staff of the category only, once
  every 5 minutes per ticket.
- No new permission: existing categories would all have lacked it.
- Shown by default. A category whose buttons were already saved keeps its list:
  the action is in its "…" menu until it is ticked in `/config`. A ticket already
  open gets it when its message is redrawn (a move); `/ticket nudge` works at once.
