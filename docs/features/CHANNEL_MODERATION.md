# Channel moderation

Commands that act on a channel rather than on a member. Today: `/clear`
`/lock` (`/verrouiller`), `/unlock` (`/déverrouiller`) and
`/slowmode` — all in the same cog, `cogs/channel_moderation.py` (MDY-182).

| Layer | File |
|---|---|
| Pure rules (no Discord, no DB) | `core/channelmod/clean.py`, `core/channelmod/lock.py` |
| History walk + deletion | `services/channel_clean_service.py` |
| Lock / unlock + schedule | `services/channel_lock_service.py` |
| Slowmode + Adaptive Slowmode hand-over | `services/channel_slowmode_service.py`, `core/channelmod/slowmode.py` |
| Manual slowmodes that pause the adaptive module (table `channel_slowmode_holds`) | `db/repositories/slowmode_holds.py` |
| Locked channels (table `channel_locks`) | `db/repositories/channel_locks.py` |
| Cards | `utils/clean_views.py`, `utils/lock_views.py`, `utils/slowmode_views.py` |
| Slash commands, permission gates, auto-unlock sweeper | `cogs/channel_moderation.py` |
| Tests | `tests/test_channel_clean.py`, `tests/test_channel_lock.py`, `tests/test_channel_slowmode.py` |

## `/clear [amount] [member] [filter]`

Deletes the latest messages of the channel where it is run (1 to 1000).

- **`amount`** — required, a Discord `Range` 1..1000. It is the number of
  messages to **delete**: with a filter, the command keeps reading the history
  until that many matching messages are found.
- **`member`** — only that person's messages (a `User`, so a member who left
  can still be cleaned).
- **`filter`** — `Bots` (any bot or webhook), `Links` (`http(s)://`, `www.`,
  `discord.gg/…`, `discord.com/invite/…` in the text) or `Attachments`. A member
  and a filter combine (links posted by X).
- Works in text, voice and stage channels and in threads (the types that have
  both `history` and `delete_messages`).

The answer is ephemeral: the channel itself is left clean, with no
"X messages deleted" line to delete in turn.

### The 14-day limit

Discord refuses to bulk-delete a message older than two weeks. The walk reads
the history newest first, so the first message past the limit means every
following one is too old too. Moddy keeps a 10-minute margin
(`BULK_SAFETY`): a message that turns 14 days old *while the command runs*
would make the whole bulk request fail (error 50034).

When the amount is not reached because of that, the walk keeps counting the
matching old messages **it would still have needed** and the card says
"`N` messages older than 14 days were not deleted". Nothing is ever deleted
one by one to get around the limit (slow, rate-limited, and not what a
moderator expects).

### Other rules

- Typed as `!clear 10`, it deletes 10 messages *above* the command, then the
  command itself.

- **Pinned messages are kept** and counted in a dim note.
- **Scan limit**: at most `SCAN_LIMIT` (3000) messages are inspected, so a
  strict filter (one quiet member) cannot make the bot walk a whole channel.
  The card says so when the limit ended the search.
- **One clean at a time per channel** (in-memory set): two overlapping runs
  would count the same messages twice.
- The real count comes from what Discord accepted, chunk by chunk (100 per
  call). A refusal in the middle (2FA server, a permission changed meanwhile)
  ends the run and the card, in the warning colour, shows what *was* deleted —
  never a "done" that did not happen. If a chunk contains messages deleted in
  the meantime (`NotFound`), that chunk is retried one message at a time.

### Permissions

Checked in the channel, where Discord checks them
([DISCORD_PERMISSIONS.md](../guides/DISCORD_PERMISSIONS.md), "Bulk Delete"):

- the **member** needs *Manage Messages* in this channel
  (`interaction.permissions`, computed by Discord). The command's
  `default_permissions(manage_messages=True)` is only a hint that server admins
  can override in Integrations, so it is re-checked;
- **Moddy** needs *Manage Messages* and *Read Message History* in this channel
  (`interaction.app_permissions`). Every missing permission is reported at
  once; without *View Channel* only that one is reported (implicit deny).

Neither is a guild-level requirement, so a permission granted only on the
channel is enough, and Moddy never needs Administrator.

### Logs

When the Server logs record bulk deletions in that channel, `/clear` writes
**one** `message_bulk_delete` entry itself
(`core.serverlogs.listeners.messages.open_clear`): channel, real count, authors,
oldest / newest message, `/clear`, the moderator, and a `.txt` transcript of
**every** deleted message. The gateway's own delete events for those messages
are muted (`LogService.mute_deletions`): they would give one entry per
100-message call, a transcript limited to the cached messages, and Moddy as the
author. The audit-log reason (`/clear by <moderator> (<id>)`, server language)
stays. If the server does not log bulk deletions, nothing is muted.

The command also writes one INFO line (guild, channel, moderator, requested,
deleted, old, pinned, scanned, failed).

### Localization

- Command name, description, the three parameters and the three filter choices
  are in the 32 `locales/commands/*.json` (`clear` in French too). The choice
  values (`clean_bots`, `clean_links`, `clean_attachments`) are prefixed because
  the `choices` table is global to every command.
- Answer texts: `commands.clean.*` in the five locale files. The singular /
  plural wording is two keys (`deleted_one` / `deleted_other`, …).

## `/lock [channel] [reason] [duration]` and `/unlock [channel]`

`/lock` stops members from writing in a text channel; `/unlock` puts the
permissions back **exactly** as they were. Both default to the current channel.

### What a lock changes

- **@everyone is denied** `send_messages`, `send_messages_in_threads`,
  `create_public_threads`, `create_private_threads` (`channelmod.lock.LOCK_PERMISSIONS`).
  Only the ones **Moddy itself holds** in the channel are touched: Discord does
  not let a bot allow or deny a permission it does not have (Edit Channel
  Permissions). Without `send_messages` the command refuses with a clear error.
- **Staff keep writing**: every role with *Manage Channels / Messages / Server /
  Roles*, *Timeout*, *Kick* or *Ban* (and no Administrator, which bypasses
  overwrites on its own) gets an explicit allow, because a role allow beats the
  @everyone deny. At most 25 roles (highest first); the answer says when the
  cap left some out.
- **Moddy keeps writing** (an allow on its own member), so it can post the
  notice and does not lock itself out.
- Order: staff and Moddy are written first, @everyone **last**, so nobody who
  must keep writing ever loses access in between.

### Reversible by construction

1. The overwrites about to be touched are read (**snapshot**: allow / deny /
   unset, per role or member).
2. The row is written in `channel_locks` **before** anything changes.
3. The overwrites are applied. A Discord refusal mid-way rolls back what was
   already changed and deletes the row: a failed lock leaves the channel as it was.
4. The "locked" notice is posted (best effort — a missing permission only adds a
   warning line to the answer).

`/unlock` restores **per permission**, not the whole overwrite: a change an admin
made to something else in between is kept, and an overwrite that ends up empty
is deleted. A role or member that no longer exists is skipped and counted.
If Discord refuses the restore the row stays, so the same command can be rerun.

`/unlock` on a channel with **no row** (not locked by Moddy) answers
"Not locked by Moddy" and changes nothing. `/lock` on a channel whose @everyone
already cannot write (set by hand) answers "Nothing to lock"; a stale row
(somebody reopened the channel by hand) is replaced.

### Duration and the automatic unlock

`duration` accepts `30m`, `2h`, `1d12h`, `1w`, or a bare number of minutes
(1 minute to 30 days). It is stored as `unlock_at`; **nothing lives in memory**.
A 30-second sweeper in the cog (guarded per iteration) claims the due rows and
calls `ChannelLockService.auto_unlock`, so a lock that expired while the bot was
down is lifted on the first pass after the restart. A failed attempt is retried
5 minutes later, abandoned after 5 tries (logged). A deleted channel (gateway
event or sweeper) drops its row. `/unlock` cancels the schedule by deleting it.

### Messages

**Embeds, not Components V2** — the one exception to that project rule, asked on
the review of PR #458. Orange (`#FFAA00`) when locked, green (`#36CE36`) when
unlocked, the moderator's avatar, `@name` and the date in the footer.

- In the channel, in the **server** language: title, then the reason and the
  auto-unlock time (`<t:…:R>`) when there are any. The notice is taken down on
  unlock and replaced by the green card ("unlocked automatically" in the footer
  when the duration ended). Posting it needs *Embed Links*; without it the
  answer says the notice could not be posted.
- To the moderator, in their own language, ephemeral.
- No interactive component (nothing to persist). The lock icon is `LOCK`;
  `CHANNEL_UNLOCK` for unlocked (`lock_open`).

### Permissions

- **Member**: *Manage Channels* in the target channel (`interaction.permissions`
  for the current channel, `permissions_for` for another).
- **Moddy**: *Manage Permissions* (`manage_roles`) **in the channel**
  (`channel_missing`, where Discord checks it) — never Administrator.

### Logs

Every change is an audit-log entry whose reason names the moderator in the
**server** language (`/verrouiller par <moderator> (<id>) : <reason>`, `/déverrouiller
par …`, `Déverrouillage automatique (durée écoulée)`), which the Server logs
`channel_permissions_update` event already shows. The commands also write one
INFO line (guild, channel, moderator, until, staff roles).

### Localization

Names, descriptions and parameters in the 32 `locales/commands/*.json`
(`verrouiller`, `déverrouiller`…); texts under `commands.lock.*` in the five
locale files.

## `/slowmode <duration> [channel]`

Sets the slowmode of a text or voice channel (default: the current one).

- **`duration`** — `10s`, `5m`, `1h30m`, a bare number of **seconds** (what the
  Discord UI shows), or `0` / `off` to remove it. Any value from 0 to **6 hours**
  is valid (Discord's `rate_limit_per_user`), not only the presets of the UI.
  Above 6 hours the command answers "Too long" and changes nothing; a value that
  is not a duration answers "Invalid duration".
- **Permissions**: the member needs *Manage Channels* in the channel; Moddy
  needs *Manage Channels* there (`channel_missing`, so a channel it cannot see
  reports `view_channel`). A Discord refusal is reported, never confirmed.
- Setting the value it already has does not call Discord and says so.
- **Logs**: the audit-log reason names the moderator in the server language
  (`/slowmode par <moderator> (<id>) : 5m`), and the Server logs'
  `channel_slowmode_update` entry shows it. One INFO line as well.

### Adaptive Slowmode: the moderator wins, the module pauses

Adaptive Slowmode (`modules/adaptive_slowmode.py`) re-applies a delay whenever the
activity changes level, so a manual value on a channel it watches would be undone
within minutes. The choice (MDY-242 left it open): **the manual value stands and
the module pauses on that channel**, and the answer card says so.

- `/slowmode 30` on a watched channel → a *hold* is written
  (`channel_slowmode_holds`: channel, delay, who) and set on the module instance
  (`AdaptiveSlowmodeModule.hold`). The module keeps measuring activity (the
  baseline stays honest) but applies nothing there.
- `/slowmode 0` → the hold is deleted and the channel goes back to the module
  (`release`: its level restarts below 0 so the very next pass applies what the
  activity calls for, even the configured minimum). The card says so.
- Somebody changes the value by hand (Discord settings) while it is held → the
  hold is **stale** (`channel.slowmode_delay != held value`): it is dropped and the
  module takes the channel back. A manual value is never fought over.
- Channels the module does not watch get no hold at all (no row piles up).
- The hold is stored, not only in memory: `load_config` reads the guild's holds,
  so the pause survives a restart. If the database is down, the slowmode is still
  applied and the module is still paused in memory (logged).
- The hold is set on the module **before** the edit and rolled back if Discord
  refuses, so the module cannot undo the new value in between.

## Not done / follow-ups

- Not an `@action` (module foundation, rule 14): `/clear` is a moderation
  command, not a module feature, like `/ban` and `/mute`. If Shades or the
  dashboard need it, declare `channel.clean` in `services/` and call it from
  the slash command through `actions.adapters.slash`.
- No case is recorded: a purge is not a sanction on a person.
