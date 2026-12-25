# Personal data rights — `/privacy`

> Where a user exercises their GDPR rights from Discord: a copy of their data,
> erasure, refusal of the message history, and a form to the team for the rest.
> Read this before adding a table to `db/base.py` or touching `core/privacy/`.

Public policy: `https://moddy.app/privacy`. This page describes what the code
does; it is not legal advice.

## Which right, where

| Right (GDPR article) | In the panel | Action |
|---|---|---|
| Access (15), portability (20) | **Download** | `privacy.export` |
| Erasure (17) | **Delete**, then the team for what is kept | `privacy.erase`, `privacy.request` |
| Objection (21) to the message history | **Refuse** / **Allow** | `privacy.history` |
| Rectification (16), restriction (18), other objections (21), automated decisions (22), consent withdrawal (7) | **Write to the team** | `privacy.request` |
| Complaint (77) | link to the CNIL | — |

`/privacy` works everywhere (servers, DMs, user install), is **always
ephemeral**, and stays open to a **globally suspended** user
(`utils/global_sanctions.py`). Every action concerns whoever clicks: no
parameter names a user. Humans only: a shade can never call them.

## Pieces

| File | Role |
|---|---|
| `core/privacy/registry.py` | **every table classified**: exported columns, fate, erasure SQL |
| `core/privacy/export.py`, `deadline.py` | the ZIP; the one-month deadline |
| `db/repositories/privacy.py` (`bot.db.privacy`) | `collect`, `erase`, `support_cards`, `erased_since` |
| `services/privacy_actions.py` | the four actions |
| `utils/privacy_views.py`, `cogs/privacy.py` | panel (persistent), forms, result cards; the command |

## Adding a table

`tests/test_privacy.py` fails until the table is in `SOURCES`, `SPECIAL` or
`NOT_ABOUT_A_USER`. For a `Source`, list the columns by hand and leave out other
people's ids. Fates: `ERASE` (with a category and a statement in `ERASURES`),
`KEEP` (a request to the team; explain it in `privacy.panel.kept.body`), `AUTO`
(deleted by itself soon).

## The export

`moddy-data.zip` = `README.txt` (user's language) + `data.json`. Ids are text. At
most 20,000 rows per table and 500 ticket transcripts; what was cut is named in
`incomplete_lists`. One export per 5 minutes per person, two at once overall. A
table that cannot be read fails the whole export rather than leaving a hole.

Deliberately withheld, and said in the README: AltGuard score and reasons,
moderators' identity and internal notes, other people's ticket messages. Not in
this database, so not included: AltGuard service, Stripe, dashboard, Brocoli. The
message vault can only be read with a message id, so it cannot be listed.

## Erasure

| Category | What goes |
|---|---|
| `preferences` | language, theme, timezone, incognito (badges and billing stay) |
| `reminders`, `saved_messages` | the rows |
| `activity` | XP, balances, invitations; settled purchases become anonymous (the shop counts its stock). At most once per 24 h, or the daily gift could be farmed |
| `messages` | text of inter-server messages + the message vault keys |
| `notifications` | stored DMs, except sanctions, payments and reported ones |
| `support` | closed requests, their exchange and the team's card; ticket ratings become anonymous. Personal data requests stay: proof of an answer |
| `technical` | errors, usage events; API calls become anonymous |

One transaction per category. The answer lists what was erased **and** what
failed. `action_runs` keeps what was erased and when.

Not erased by itself: cases, AltGuard, tickets, saved roles (leaving would lift a
punitive role), billing, security alerts, action log, one-time rewards, pending
orders, running temporary roles.

## Requests to the team

A [support request](SUPPORT_REQUESTS.md) of kind `privacy`: same card, same reply
flow, with the right and the date to answer by (one calendar month). Channel:
`MODDY_PRIVACY_REQUEST_CHANNEL_ID`, else the bug report channel. Nothing reminds
the team of the deadline.

## Known limits

- Refusing the message history means server logs no longer show the text of that
  user's deleted messages once they left the bot's memory. Any member can do it.
- A database backup taken before an erasure still holds the data (and the vault
  keys) until it expires, see [MESSAGE_VAULT.md](MESSAGE_VAULT.md) § 8.
- Log messages and tickets already posted in a server's channels belong to that
  server: Moddy does not delete them.
