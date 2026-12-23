# Temporary voice channels

> Module `temp_voice` — "join to create". Linear: MDY-195 (bot side: MDY-222;
> backend MDY-223 and dashboard MDY-224 are separate, see *Backend / dashboard*).

A member joins a **creator** voice channel. Moddy creates a voice channel named
after them, moves them in and posts a **control panel in the channel's own
chat**. The channel is deleted once it has been empty long enough — including
when the bot was down while it emptied.

## What a member sees

The panel is one container: name, owner and status beside the owner's avatar
(the lock and eye icons follow the state), a **Details** fold
(`Collapsible`: camera / activities / soundboard on or off, invited and blocked
counts, age; no separator next to it, Discord draws its own), then every control
sits in one of two "…"
menus (`OverflowMenu`, Discord allows 8 actions per menu), each one the
accessory of a labelled line. **Channel**: Rename, Limit, Lock / Unlock, Hide /
Show, Settings, Waiting room, then Delete (danger). **People**: Invite, Remove, Block, Access list, Transfer.
Actions keep the ids `moddy:tempvoice:panel:<action>` and the panel's persistent
shell declares them, so they survive a restart. **Take over** is the one exception: a
blue button with its own line, shown only when the owner is away, because whoever
needs it is not the owner. No accent colour.

| Control | What it does |
|---|---|
| Rename | Modal. Discord allows 2 renames / 10 min / channel; a third is refused up front (`rename_limited`) instead of stalling Moddy's request queue |
| Limit | Modal. `0` / empty = none, `1` refused, capped by the server's maximum |
| Lock / Unlock | `@everyone` loses *Connect*. Invited members and the owner still get in |
| Hide / Show | `@everyone` loses *View channel*. People already inside keep a **temporary** access until they leave |
| Settings | Allow or forbid camera / screen share, activities, soundboard (`@everyone` overwrite) |
| Invite | Several members at once. They can join even locked/hidden. Told by DM through `bot.notifications`; if their DMs are closed, mentioned in the channel chat |
| Remove | Disconnect (not a ban) |
| Block | Disconnect + deny View/Connect. Wins over an invitation. Mirrored on the waiting room |
| Access list | Who is invited / blocked, with a select to undo one |
| Transfer | New owner must be in the channel |
| Waiting room | Open / close (see below) |
| Delete | Confirmation, then the channel and its waiting room go |
| Take over | Shown only when the owner is not in the channel and the server allows it |

The owner, a member with **Manage Server**, and holders of a configured
**moderator role** may use the panel. Anybody else gets a refusal card.

**Moderator roles** (`manager_role_ids`, main `/config` screen) also see and join
every temporary channel, locked or hidden: each channel carries a role overwrite
allowing *View* + *Connect*. An owner cannot block a moderator
(`target_is_moderator`). When the roles change, live channels follow in the
background (`set_moderators` → `sync_moderators`). `@everyone` is always ignored.
A full channel stays full: a moderator without *Move Members* does not go past
the member limit.

## Waiting room

A voice channel placed next to the main one (`Waiting · <name>`), where
`@everyone` may join but not speak, stream or use the soundboard. Someone who
joins it triggers **one** card in the main channel's chat: *"<@member> asks to
join this channel"*, their avatar on the right, a hint saying the owner can
accept or refuse (and mentioning them), and two buttons under the frame
(*Accept* / *Refuse*, dynamic items carrying the member's id). Accepting gives a
**temporary** access and moves them; the access ends when they leave. Refusing
disconnects them and blocks a new request for 30 s. Invited members walk
straight through, blocked members are disconnected. The room is renamed with the
main channel and deleted with it.

**Who does not need a request:** the owner, anyone with **Manage Server**
(administrators and the server owner included), holders of a moderator role and
invited members go straight in — test the card with a plain member account.
Every branch of the join is logged at INFO (`Waiting room …`), a failed post at
WARNING.

Server setting `waiting_room`: `off` / `optional` (the owner opens one) / `auto`
(every channel gets one).

## Configuration (`guilds.data.modules.temp_voice`)

Described by `modules.temp_voice.TempVoiceConfig` (`CONFIG_SCHEMA`); normalized
by `tempvoice.config.normalize_config` (never raises: a bad value becomes its
default, unknown keys such as `state` / `app` survive).

| Key | Meaning |
|---|---|
| `creator_channel_ids` | up to 5 voice channels; **required** (a stored configuration is an active module) |
| `category_id` | where channels go; empty = under the creator channel |
| `name_template` | `{user}` (display name), `{username}`, `{count}`; default `{user}` |
| `default_limit` / `max_limit` | starting limit (0 = none) / highest an owner may set (≤ 99). The starting limit is clamped to the maximum |
| `default_locked` | new channels start locked |
| `actions` | panel actions available to owners (`rename limit lock hide settings invite kick block access transfer waiting_room delete`) |
| `empty_delay` | seconds an empty channel lives: `0 30 60 300 600 1800 3600` (there is deliberately no "never") |
| `max_per_user` | `1 2 3 5`. Joining a creator again with the maximum reached takes the member to their newest channel |
| `owner_left` | `claim` (anyone inside may take over) / `transfer` (automatic) / `keep` |
| `waiting_room` | `off` / `optional` / `auto` |
| `manager_role_ids` | up to 5 moderator roles: use every panel, join locked / hidden channels |
| `logs_channel_id`, `log_lifecycle`, `log_settings`, `log_members` | activity log |

`/config` has two screens (Discord caps a message at 40 components): **main**
(creators, category, name + limits, panel actions, moderator roles) and
**advanced** (lifetime, per-member limit, owner-left behaviour, waiting room, log). Moving
between them is disabled while there are unsaved changes, so the working copy
never has to travel in a custom_id.

## Architecture

```
tempvoice/                 pure rules: config, names, overwrites, who may do what
db/repositories/temp_voice.py   temp_voice_channels / _access / _logs
services/temp_voice_service.py  every Discord call — bot.temp_voice
cogs/temp_voice.py         listeners + 15 s sweeper + boot recovery
utils/temp_voice_views.py  panel, pickers, access list, settings, delete, request + log cards
modules/temp_voice.py      TempVoiceModule (per guild)
modules/configs/temp_voice_config.py   the two /config screens
```

- **The database is the registry.** A channel is temporary because it has a row.
  `TempVoiceService._active` / `_waiting` mirror the ids in memory so that
  `on_voice_state_update` (every join/leave of every server) answers without a
  query.
- **The channel a click comes from is the channel it is about.** The panel
  lives in the voice channel's chat, so no custom_id carries a channel id
  (static, persistent). Every callback calls `TempVoiceService.resolve(interaction)`
  → record + settings + clicker's right to act. A panel clicked months later is
  exactly as safe as a fresh one.
- **Nothing waits in memory.** An empty channel is `empty_since` on its row.
  The sweeper (`SWEEP_SECONDS = 15`) deletes what is due; delay `0` is handled
  inline. A restart loses no deletion.
- **Boot recovery** (`reconcile`, first sweeper run, after `hydrate`): a row
  whose channel vanished is dropped (and its waiting room deleted); an empty
  channel gets `empty_since`; an occupied one is cleared; a waiting room that
  vanished is forgotten; stale one-time accesses are revoked; an owner who left
  the server follows the `owner_left` policy. A guild the bot cannot see is
  left alone (not proof the channel is gone). One broken row never stops the
  pass.
- **Emptiness is `channel.voice_states`**, bots excluded; a member the cache
  does not know counts as present (wrongly deleting a busy channel costs more
  than keeping an empty one a little longer).
- **Contain failures** (rule 13): every Discord call goes through `_call`
  (`Forbidden` → `bot_forbidden`, `NotFound` → `channel_gone`, other HTTP errors
  → `discord_error`); panel redraws and logs never raise; creation is guarded
  per member (`_creating` lock + 3 s cooldown) so a join storm cannot flood.
  Missing permissions at creation degrade silently (one warning per 10 min per
  guild).
- **A refusal is a `TempVoiceError(key)`** carrying an i18n key under
  `modules.temp_voice.errors`; the views turn it into a card in the clicker's
  language.

### Permissions (rule 12)

`REQUIRED_BOT_PERMISSIONS = [manage_channels, manage_roles, move_members]`
(guild-scoped: create channels, write overwrites, move members). Per channel
(`channel_requirements`): creators need *View*, *Connect*, *Move members* (and
*Manage channels* when no category is set); the category needs *View* +
*Manage channels*; the log channel *View* + *Send*. Never `administrator`.

### Notifications (rule 11)

The invitation DM goes through `bot.notifications.send_dm` with
`NotificationSource.service_guild("temp_voice", …)` (`ContentAuthor.MODDY`: the
words are Moddy's, nothing to report). Placeholders stay in the stored body
(`{inviter}`, `{channel}`, `{server}`); service registered in
`notifications/models.py::SERVICES`.

### Persistence (rule 8)

Registered views (`utils/persistent_views.py`): `TempVoicePanelView`,
`TempVoicePickView`, `TempVoiceAccessView`, `TempVoiceSettingsView`,
`TempVoiceDeleteView`, `TempVoiceConfigView`, `TempVoiceAdvancedConfigView`,
plus `TempVoicePersistence` (the waiting room's `TempVoiceDecisionButton`
dynamic item, template `moddy:tempvoice:waiting:(accept|deny):<user id>`).
Modals (rename, limit, name template, limits) are one-shot by Discord's design.

### Logs

Every action is stored in `temp_voice_logs` (pruned after 30 days) and, when
`logs_channel_id` is set, posted as a Components V2 card using the server-log
icon set (`LOG_EMOJIS`). Three switches: lifecycle, settings, members.

## Tables

`temp_voice_channels(channel_id PK, guild_id, owner_id, creator_channel_id, name,
user_limit, locked, hidden, waiting_channel_id, panel_message_id, created_at,
empty_since)` · `temp_voice_access(channel_id → channels ON DELETE CASCADE,
user_id, kind allow|deny|temp, added_by, created_at, PK(channel,user,kind))` ·
`temp_voice_logs(id, guild_id, channel_id, actor_id, target_id, action, details
JSONB, created_at)`. See [DATABASE.md](../infra/DATABASE.md) § 22.

## Backend / dashboard (not done)

The dashboard (MDY-224) edits `guilds.data.modules.temp_voice` directly and the
backend (MDY-223) notifies the bot the usual way (`module_updated`); the bot
reloads the config and re-registers the creators. The schema above is the
contract. Still to do on the bot side if the dashboard needs it: live actions
from the dashboard (mute / deafen / move, as the reference bot offered) are
**not** implemented.

## Testing with Moddy as a member

`@Moddy d.join <voice channel link | #mention | id>` makes Moddy enter a voice
channel (a gateway voice-state update only, muted and deafened: no audio
connection, no voice library needed), `@Moddy d.leave` takes it out (dev
commands, so Developers only; the `/dev` slash versions exist on OFFICIAL
servers). For this module **Moddy's own account counts as a regular member**:
joining a creator channel creates a channel it owns, joining a waiting room
posts a request card: for the manager check Moddy is a plain member, even
though its role often has Administrator, which would otherwise let it straight in). Other bots are still ignored
(`TempVoiceService.is_other_bot`). In production Moddy never enters a voice
channel on its own, so the exception only applies to this test account.

## Known limitations

- **Icons.** Four are waiting for their upload (module, invite, remove,
  transfer) and render as no icon, see [EMOJIS.md](../guides/EMOJIS.md).
- **No `@action` declarations.** The panel calls the service directly, which is
  the one path for permissions here (`resolve`), but it does not yet go through
  the `actions/` runner (no `action_runs` audit, not usable by Shades). Declaring
  the panel verbs there is a follow-up.
- **Slash commands** are not provided; the panel is the interface.
- Renaming is bounded by Discord's 2 / 10 min limit, tracked in memory per
  process (a restart forgets it; Discord then answers 429 and the call fails).
