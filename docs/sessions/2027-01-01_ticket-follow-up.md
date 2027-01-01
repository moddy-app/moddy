# 2027-01-01 — Automatic follow-up of tickets

## Done

- Per category, off by default: at the opening only the member is pinged, Moddy
  nudges them after a delay, closes the ticket after X silences or bare
  greetings, and pings the staff once the request is described.
- First use of Amazon Bedrock on this branch: `gateway/adapters/bedrock.py`, and
  `metadata["private"]` to keep the texts of a call out of the staff logs.
- `/config` (button + modal), 5 locales, dashboard and backend on their own branches.

## Files

`core/tickets/`, `services/ticket_follow_up.py`, `gateway/`, `db/base.py`,
`db/repositories/tickets.py`, `modules/tickets.py`,
`modules/configs/tickets_category_config.py`, `services/ticket_service.py`,
`services/modmail_service.py`, `cogs/tickets.py`, `utils/ticket_views.py`,
`tests/test_ticket_follow_up.py`, docs.

## Decisions

- Any doubt (no key, quota, outage, unreadable verdict) counts as an answer: the
  cost is a ping, never a ticket closed on somebody who had explained.
- Two attempts at least, so nobody is closed without a warning.
- Opening only. It does not start again later in the conversation.

## Follow-ups

- `BEDROCK_API_KEY` has to be set by hand in production (sealed in `dev`).
- Never run against the real Bedrock or the real Discord. The model id and its
  price (cost table of `gateway/config.py`) come from the `shades` branch.
- `shades` has its own `gateway/adapters/bedrock.py`: expect a conflict there.
- "New request" icon added the same day: `TICKET_REQUEST` (Material
  `mark_chat_unread`, white + `_dark`).
- Privacy policy: AWS (Bedrock) to add to the processors.
- Deploy the backend first, then the bot, then the dashboard.

# Redesign of the follow-up messages

Jules did not like the first version. Hourglass (`PENDING`) instead of the bell,
which is now only the nudge by hand; the ping is part of the sentence, one short
instruction, the closing date in small text. No colour except yellow for the last
reminder (its own wording, `follow_up.last`) and green when the request is there.
