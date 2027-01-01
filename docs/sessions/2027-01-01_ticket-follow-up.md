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

- `BEDROCK_API_KEY` is set in production. The prompt was checked against the real
  Bedrock (11 messages, all read right); never run on the real Discord. The model id and its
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

# A state of its own

Asked by Jules: a ticket that waits for its member looked like one nobody had
taken (red).

- 🟡 in front of the channel name while the follow-up runs
  (`is_waiting_for_member`), also in a category without claiming. Red again once
  the member answers, green / purple when somebody claims / escalates.
- `/ticket info` says "Waiting for the member"; the dashboard has its own group,
  fed by `follow_up_since`, which the backend now returns.
- `sync_status_prefix` runs one rename per channel and ends on the last state:
  Discord allows two renames per ten minutes, and there is one state more.
- The first sweep after a start gives its colour to the tickets already waiting.
- A nudge by hand does not turn a ticket yellow: it has no wait to follow.

The minimum delay went from 10 to 5 minutes (asked by Jules): with two attempts,
a silent ticket closes after 10 minutes. 5 and 10 are offered in the menus.

# The opener leaves the server

Asked by Jules. In a category with the follow-up, a departure starts a countdown
(`owner_left_at`, delay × attempts) shown on the departure card, with a **Keep
open** button. Claimed and escalated tickets and modmails have none. Coming back
cancels it. Before this, a silent ticket kept nudging somebody who was gone.

The server log of a Discord AutoMod action now carries the AutoMod icon
(`automod_icon`) in place of the generic sliders (`Filter`).

# The timer can start with the claim

Asked by a server owner: nothing should close before somebody of the staff has the
ticket. `follow_up_on_claim`, per category, off by default. Same server: the cards
kept a countdown after the claim and looked about to close; `_retire` removes it.

Brocoli in DMs was turned on in production (`BOT_ASSERT_ALLOWED_GUILDS=*`, then
`BROCOLI_DM_ENABLED=true`). Each conversation has a thread for the team
(`services/brocoli_threads.py`), relayed like a modmail. Writing there leaves Brocoli in
charge; a button takes over and another hands back. `/privacy` deletes the thread.

Bedrock has a hard cap of about 10 EUR a month for the bot (`gateway/budget.py`), another for
Brocoli in the backend, in the same `ai_spending` table. Brocoli says so when its own is reached.

Configuration requests left to the team without a word: a slow member lookup no longer
shows the form, the form itself is answered by Brocoli, and the reason is logged. "Started a
thread" notices are deleted from the team's channel.

Modmail and Brocoli signature: no profile card under the message, no `\` in the username
(`utils/members.py::bold_username`, no link: even between `<>` the card came back).
