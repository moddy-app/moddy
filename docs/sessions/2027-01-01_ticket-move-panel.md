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

- The notice has no icon: `TICKET_MOVE` is a placeholder (folders). Proposed:
  Material `drive_file_move`, white + `_dark`.
- The channel topic keeps the name of the category the ticket was opened in.
- A move pings nobody.
