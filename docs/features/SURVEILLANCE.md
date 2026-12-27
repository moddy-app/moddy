# Surveillance

Watch one member's activity for a limited time (MDY-198). Module `surveillance`.

## Two ways of being told

| Mode | What happens | Needs |
|---|---|---|
| `ping` | The server logs ping one or several roles on each log about the member | Logs module logging at least one of the chosen actions, and a role to ping |
| `forum` | One forum post per member; the log messages about them are written in it, with or without a ping | A surveillance forum |

Without the Logs module, only `forum` is offered. Mode, ping and actions are
chosen **per surveillance**, on the private card `/surveillance open` answers with.

## Commands

`/surveillance open <member> <reason> [duration]`, `pause`, `resume`, `end`, `list`.
Allowed: Manage Server, or one of the configured staff roles. Nobody watches the
server owner, a member at or above their own role, a bot, or themselves. Moddy's
own role does not matter (watching only reads). A pause does not move the end date.
At most 25 running surveillances per server; a member has at most one.

## Actions

`core/surveillance/events.py` maps log events to the actions of the card:
messages sent / edited / deleted / published, reactions, voice, roles, nickname
and avatar, joins and leaves, sanctions, commands, channels, threads, role
management, server settings, invites, emojis / stickers / sounds, events and
stages, polls, webhooks and apps, AutoMod rules, cases / reports / notes. There
is no catch-all: a new log event must be given an action (a test checks it). **Messages sent and
reactions are not server log events**: only the forum mode can watch them
(`cogs/surveillance.py` listens for them). Presence is not watched (the intent
is off).

## Delivery

- The log service (`core/serverlogs/`) builds an entry when the server logs the
  event **or** a forum surveillance wants it (`service.wants`). An entry nobody
  logs is delivered to the posts only, and ignores the logs' ignore lists.
- `LogEntry.involves()` says who an entry is about or done by.
- Ping mode: the mention is put on the first destination of the log, sent by the
  bot (not the webhook) with role mentions only. The role must be mentionable
  unless Moddy has *Mention Everyone*.
- What happens inside the surveillance forum is never relayed.

## Lifecycle, retention

- `draft` (card open, dropped after 1 h) → `active` ⇄ `paused` → `ended`.
- The bot's 1-minute sweeper ends the expired ones, then deletes the forum post
  and the row once `retention_days` passed. Deleting a post needs *Manage
  Threads*; without it the row stays and the purge is retried.
- Deleting the module's config ends every running surveillance.
- Opening, pause, resume and end are server log events (`moderation` category).

## Stored config (`guilds.data.modules.surveillance`)

| Key | Type | Default |
|---|---|---|
| `forum_channel_id` | snowflake \| null | null |
| `ping_role_ids` | list (≤ 5) | `[]` |
| `staff_role_ids` | list (≤ 10) | `[]` |
| `max_duration_days` | 1..90 | 30 |
| `retention_days` | 1..90 | 30 |

A config needs a forum or a role to ping. Table: `surveillances` (bot writes, backend reads).

## Limits

- The deletion of a message that is no longer cached is attributed only if it was
  sent during a forum surveillance (memory, lost on restart) or if the message
  vault holds it (logged servers).
- `/privacy` export includes the surveillances about the person: a watched member
  who asks for their data learns that they were watched.
- The watched member is told nothing by Moddy. The server is responsible for
  its own information duties.
