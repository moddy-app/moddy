# Personal data rights: `/privacy`

> Where a user downloads or deletes their data from Discord, on every Moddy
> service. Any other request (rectification, objection…) goes to the support.
> Read this before adding a table to `db/base.py` or touching `core/privacy/`.

Public policy: `https://docs.moddy.app/legal/privacy`. This page describes what
the code does; it is not legal advice.

`/privacy` works everywhere (servers, DMs, user install), is **always
ephemeral**, and stays open to a **globally suspended** user
(`utils/global_sanctions.py`). Every action concerns whoever clicks: no
parameter names a user. Humans only: a shade can never call them.

## Pieces

| File | Role |
|---|---|
| `core/privacy/registry.py` | **every table classified** (exported columns, fate); the categories a person can erase and who holds them |
| `core/privacy/report.py` | `moddy-data.html`, the page to read: themes, names of the lists and columns, what is hidden |
| `core/privacy/export.py` | the ZIP; `removed()`, what a second reading no longer finds |
| `db/repositories/privacy.py` (`bot.db.privacy`) | `collect`, `erase`, the unfinished erasures |
| `services/privacy_actions.py` | `privacy.export`, `privacy.erase`, the receipt, the retries |
| `services/altguard_client.py`, `services/backend_privacy_client.py` | the two other services |
| `services/altguard_reset.py` | back behind the AltGuard gates |
| `utils/privacy_staff_views.py`, `staff/commands/manage/privacy.py` | `/manage privacy`, the same thing for someone who asked the team |
| `utils/privacy_views.py`, `cogs/privacy.py` | screens (persistent); the command and the 10 min retry loop |

## Services

| Service | Export / erase | Auth |
|---|---|---|
| Moddy (this database + the message vault) | `bot.db.privacy`, `bot.message_vault` | — |
| AltGuard | `POST /altguard/privacy/{export,erase}` `{"discord_user_id"}` | `ALTGUARD_BOT_TOKEN` |
| Backend (dashboard, Brocoli, linked roles, Lineup) | `POST /internal/privacy/{export,erase}` on `BROCOLI_API_URL`; `parts` = what to erase | body signed with `TASK_STREAM_SECRET` |

moddy-feeds holds no data about a Discord user. No new variable.

## Adding a table

`tests/test_privacy.py` fails until the table is in `SOURCES`, `SPECIAL` or
`NOT_ABOUT_A_USER`. For a `Source`, list the columns by hand and leave out other
people's ids. Fates: `ERASE` (with a statement in `ERASURES`), `KEEP` (covered by
"what is kept" in `privacy.certificate.text`), `AUTO` (deleted by itself soon).

## Download

`moddy-data.zip` = `moddy-data.html` (to read) + `data.json` (to reuse, article 20).

The page is in the person's language, sorted by theme, with server names, one file,
no script and nothing loaded from outside. All stored text is escaped: part of it was
written by others. Words: `privacy.report` in the locales (a list or a column without a
name fails the tests). Technical ids stay in `data.json`, and so do rows past
`ROW_LIMIT`; the page says so.

In `data.json`: Ids are text. At
most 20,000 rows per table and 500 ticket transcripts; what was cut is named in
`incomplete_lists`. A service that does not answer is named in the message and in
`missing_services`; the database itself failing fails the export. One per 5
minutes per person, two at once overall.

Withheld, and said on the page: AltGuard score and reasons, moderators'
identity and internal notes, other people's ticket messages. The message vault
can only be read with a message id, so it cannot be listed.

## Delete

The person picks categories (`registry.CATEGORIES`) or everything, then confirms.

| Category | What goes |
|---|---|
| `reminders`, `saved_messages` | the rows |
| `activity` | XP, balances, invitations; settled purchases become anonymous. Once per 24 h, or the daily gift could be farmed |
| `messages` | text of inter-server messages + the **message vault** keys, on every server |
| `brocoli`, `lineup`, `dashboard` | the backend's parts `ai`; `lineup`; `sessions` + `linked_roles` (signs the person out) |
| `altguard` | everything AltGuard holds except the proof of consent; **the person must verify again** (below) |
| `notifications` | stored DMs, except sanctions, payments, erasure receipts and reported ones |
| `support` | closed requests, their exchange and the team's card, forms; ticket ratings become anonymous |
| `preferences` | language, theme, timezone, incognito; the email when there is no Stripe customer |
| `technical` | errors, usage events; API calls become anonymous |

Kept: cases, tickets, saved roles, billing, action log, running orders. The
categories are stored by position in sent buttons: append only.

**How it runs.** Read everything → write the request in `privacy_erasures` →
erase each service in parallel → read again. The difference is the copy given to
the person **and** the proof. What failed stays in `privacy_erasures`, and the
loop finishes it, even after a restart; it is never announced as deleted.

**One message, at the end.** While something is left, nothing is sent: what is already
erased and its only copy wait in `privacy_erasures` (`done`, `copy`), and go with the
row once the person has them. If the copy cannot be stored, it is sent at once and a
second message follows: never lose it.

**The receipt** (DM, service `privacy`):

- `moddy-deletion-certificate.txt`: reference, dates, what was erased, what is kept
  and on which legal basis, what is not covered, fingerprint of the copy, remedies;
- `moddy-deleted-data.zip`: the data as it was just before. Moddy keeps no copy;
- a button to delete the message, since nobody can delete a bot's DM themselves.

Closed DMs: the files come in the ephemeral answer. Moddy's own proof is the
notification row (reference and date, never erased) and `action_runs`.

**AltGuard.** Erasing also erases what would link a second account to the person,
so they go back behind the gate of every server where **the service** had let them
in (`altguard_members`: `verified` → `pending`, roles moved, line in the server's
AltGuard log). A `flagged` / `blocked` member stays so; one let in by a moderator
stays in. Servers run by the AltGuard mini-bot are asked through
`minibots:control` (`altguard_reset`); it re-reads the pending request in the
database, so the message alone cannot take a verification away.

## For someone else: `/manage privacy <user>` (`m.privacy`)

For a request received by email or by the support. Node `privacy_manage`
(Managers have it), checked again on every click.

- Same categories, receipt and retries. No 24 h limit on levels and money.
- **The files go to the person by DM**, in the language of their `/preferences`,
  else in English. The staff gets them, privately, only when that DM fails: to pass
  on without opening them.
- The certificate says "handled by the Moddy team" and never names the staff member.
  Who did what is in the staff log (reference, categories, never the data), and in
  `privacy_erasures.staff_id` while it is unfinished.
- It reminds the staff to check that the request comes from the account's owner:
  nothing in the code can check it (article 12.6).
- `export_for` / `erase_for` are deliberately **not actions**: the actions still
  cannot name another user.

## Moderation cases

Never erased by the command, and the certificate says why (legitimate interest,
defence of legal claims). They are in the download, without the moderator's
identity. Someone who disagrees appeals the sanction or writes to the support.
Cases have **no maximum retention** today.

## Known limits

- An erasure finished later by the loop needs open DMs. It is sent again every 12 h
  for a week after the request, then the copy is dropped.
- The history of messages is erased, not refused: new messages are captured again
  on servers that log them. `/dev vault block user` refuses it.
- A database backup taken before an erasure still holds the data (and the vault
  keys) until it expires (Railway had none scheduled on 2026-12-25), see [MESSAGE_VAULT.md](MESSAGE_VAULT.md) § 8.
