# Channel moderation

Commands that act on a channel rather than on a member. Today: `/clean`
(French: `/nettoyer`). `/lock`, `/unlock` and `/slowmode` (MDY-182) will live in
the same cog, `cogs/channel_moderation.py`.

| Layer | File |
|---|---|
| Pure rules (no Discord, no DB) | `channelmod/clean.py` |
| History walk + deletion | `services/channel_clean_service.py` |
| Answer card | `utils/clean_views.py` |
| Slash command, permission gates | `cogs/channel_moderation.py` |
| Tests | `tests/test_channel_clean.py` |

## `/clean [amount] [member] [filter]`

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

`/clean` adds nothing to the logs system, on purpose: the bulk delete produces
the gateway event the **Server logs** already turn into one `message_bulk_delete`
entry (channel, count, authors, oldest / newest message, `.txt` transcript).
That entry reads the audit-log reason, and `/clean` passes
`/nettoyer by <moderator> (<id>)` (in the **server** language), so the entry
names who ran the command. A single deleted message produces the usual
`message_delete` entry instead.

The command also writes one INFO line (guild, channel, moderator, requested,
deleted, old, pinned, scanned, failed).

### Localization

- Command name, description, the three parameters and the three filter choices
  are in the 32 `locales/commands/*.json` (French name: `nettoyer`). The choice
  values (`clean_bots`, `clean_links`, `clean_attachments`) are prefixed because
  the `choices` table is global to every command.
- Answer texts: `commands.clean.*` in the five locale files. The singular /
  plural wording is two keys (`deleted_one` / `deleted_other`, …).

## Not done / follow-ups

- Not an `@action` (module foundation, rule 14): `/clean` is a moderation
  command, not a module feature, like `/ban` and `/mute`. If Shades or the
  dashboard need it, declare `channel.clean` in `services/` and call it from
  the slash command through `actions.adapters.slash`.
- No case is recorded: a purge is not a sanction on a person.
