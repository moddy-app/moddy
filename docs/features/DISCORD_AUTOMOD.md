# Discord AutoMod (`discord_automod`)

Sets up **Discord's built-in AutoMod** from `/config`, applies the fixed rules
Discord cannot express (**message filters**), sanctions members, and watches
arrivals for raids (**anti-raid** and **lockdown**). Discord's rules block the
message before anyone sees it; Moddy's filters remove it just after.

This is not [Automod](AUTOMOD.md) (`automod_ai`, Moddy's own AI moderation).
The two modules share nothing and can run together.

## Files

| File | Role |
|---|---|
| `core/nativeautomod/rules.py` | Pure: protections, stored config, rule contents |
| `services/discord_automod_service.py` | Writing the rules, sanctions, escalation |
| `core/nativeautomod/filters.py` | Pure: the message filters, action and exemptions of every rule |
| `services/discord_automod_filters.py` | Applying the filters: removal, sanction, alert, logs |
| `utils/discord_automod_views.py` | Filter alert card and in-channel notice |
| `modules/discord_automod.py` | Module, `CONFIG_SCHEMA`, hooks |
| `modules/configs/discord_automod_config.py` | `/config` screens |
| `cogs/module_events.py` | Message, edit, `on_automod_action` and join listeners |
| `core/nativeautomod/antiraid.py` | Pure: anti-raid config and detections |
| `services/antiraid_service.py` | Joins, kicks, lockdown, lift, alert card |
| `services/discord_automod_actions.py` | `lockdown_start` / `lockdown_lift` actions |
| `cogs/antiraid.py` | 30 s sweeper that lifts expired lockdowns |
| `utils/antiraid_views.py` | Alert and lifted cards, persistent lift button |

## Protections

One Discord rule each, named `Moddy · <name>` in the server language.

| Id | Discord trigger | What it blocks |
|---|---|---|
| `words` | keyword | The server's words and phrases |
| `invites` | keyword | Invites, except the allowed ones |
| `links` | keyword | Links, except the allowed domains |
| `scams` | keyword | Fake Nitro / Steam sites, IP grabbers |
| `mentions` | mention_spam | Too many mentions, raid protection |
| `spam` | spam | Discord's spam detection |
| `presets` | keyword_preset | Discord's word lists |
| `profiles` | member_profile | Names and bios with banned words |

`words` can also match inside other words, and with anti-bypass it adds regex
patterns matching look-alike characters and separators (`m3rde`, `m-e-r-d-e`),
keeping word boundaries so `concours` passes when `con` is banned.

## Message filters

Rules Moddy applies itself, because Discord cannot count messages over time,
read attachments or measure capitals. All are off by default.

| Id | Trips when | Thresholds (default, range) |
|---|---|---|
| `flood` | `messages` sent within `seconds` | 6 (3-30), 5 s (2-60) |
| `duplicate` | the same text `messages` times within `seconds` | 3 (2-20), 30 s (5-600) |
| `caps` | `percent` of capitals in at least `min_length` letters | 70 (50-100), 10 (5-500) |
| `emojis` | more than `max` emojis | 10 (1-100) |
| `repeated` | one character more than `max` times in a row | 10 (3-100) |
| `tokens` | a Discord token in clear | none |
| `files` | an executable attachment (`.exe`, `.scr`, `.bat`, `.cmd`, `.vbs`, `.jar`, `.msi`, `.com`, `.pif`, `.ps1`) | none |

- Never filtered: bots, webhooks, the owner, members with Manage Server or
  Manage Messages. A server Moddy has sanctioned gets no filtering.
- `caps` and `repeated` ignore code, links and mentions; `emojis` ignores code.
- After a flood, what the member sends for `seconds` is removed quietly (no
  second sanction or alert).
- An edited message is checked again by `caps`, `emojis`, `repeated`, `tokens`.
- A message that trips several filters is removed once and costs the strongest
  sanction.
- A removed message with no sanction gets a short notice in the channel (8 s,
  at most once per 15 s per member).
- Each trigger posts a card in the alert channel and a `auto_moderation` entry
  in the [server logs](LOGS.md) naming the rule. A token is never repeated.
- The recent messages are kept **in memory**: a restart resets the counts.

**No double moderation.** The filters run before every other message listener
of `cogs/module_events.py`: a message they take is not relayed by inter-server
and never reaches [Automod](AUTOMOD.md).

## Actions and exemptions

Every rule, Discord's or Moddy's, has:

| Key | Values |
|---|---|
| `action` | `delete` (block or remove only, default), `warn`, `mute`, `kick`, `ban` |
| `duration_seconds` | `mute`: 3600 by default, 28 days at most. `ban`: 0 = permanent, 365 days at most |
| `exempt_role_ids`, `exempt_channel_ids` | added to the module's exemptions; a category or a parent channel counts |

Sanctions go through `services/sanction_service.apply_sanction`: case, audit log
reason, private message, Discord action, with Moddy as the moderator. Bots, the
owner and members at or above Moddy's role are never sanctioned.

A rule stored before actions existed, with `timeout_seconds`, is read as
`action: mute` for that duration. Discord's own timeout action is no longer set.

## Discord's limits

Per server: 6 keyword rules, and 1 each of spam, preset lists, mention spam and
member profile. Other bots and the server's own rules use the same slots. When
none is left the screen says **No slot left**; Moddy never deletes anyone else's
rule to make room.

## Ownership

Ids of the rules Moddy created are kept in `guilds.data.discord_automod.rules`.
A rule is edited or deleted only if its id is recorded **and** Discord names
Moddy as its creator.

Rules are written when the configuration changes: a save in `/config`, the
`configure` / `set_state` actions, a dashboard push, a server language change,
a configuration deletion. Never at boot. A rule edited by hand in Discord's
settings is put back on the next change.

Pausing the module disables its rules; deleting the configuration deletes them.

A rule Discord refuses is reported (missing permission, or refused) and the
others are still written.

## Escalating sanctions

Up to 5 steps, e.g. 2 blocks → warning, 4 → 1 h mute, 8 → ban, counted over a
chosen window (10 min to 7 days).

- Blocks by Moddy's own Discord rules and messages taken by a filter count.
- A step and the rule's own sanction never stack: the stronger one applies.
- Within 10 s, a member is only sanctioned again for something heavier.
- The count restarts after the highest step.
- The count is **in memory**: a restart starts it again.

Each block also appears in the [server logs](LOGS.md) (AutoMod category).

## Anti-raid

Three detections read the recent joins. Each has its own threshold, window
(5 to 600 s) and reaction. All are off by default.

| Id | Trips when | Default |
|---|---|---|
| `mass_join` | many arrivals (3 to 100) | 10 in 10 s, lockdown |
| `young_accounts` | arrivals with accounts younger than `max_age_days` (1 to 365) | 5 in 60 s, kick, 7 days |
| `suspicious` | arrivals sharing a custom avatar or a name stem of 4+ letters (2 to 100) | 5 in 60 s, alert |

Reactions:

- `alert`: a card in the alert channel only.
- `kick`: the accounts that tripped the detection, through
  `sanction_service.apply_sanction` (case, audit reason naming the detection).
  The DM is skipped above 5 accounts. Bots, the owner and members at or above
  Moddy's role are never kicked, and an account is never kicked twice.
- `lockdown`: see below.

Moddy runs this before the other join modules: a member it removed gets no
welcome message or role. One alert card per server per minute; a lockdown
always posts.

The join history is **in memory**: a restart resets the counts.

## Lockdown

Started by a detection, or by hand in `/config` (two steps: ask, then confirm).

- **Pause invites**: Discord's incident actions, 24 h at most. Paused direct
  messages are left as they were.
- **Close the channels**: the text channels @everyone can write in, locked with
  the same service as `/lock`, which snapshots every overwrite. A channel already
  locked with `/lock` is left alone, both ways.
- **Kick new joins** while it lasts (off by default).

It lasts `minutes` (30 by default, 0 = until lifted) and is lifted by the
sweeper, the button on the alert card, `/config`, the dashboard, or by pausing
or deleting the module. Lifting restores every permission exactly.

The state is stored in `guilds.data.discord_automod.lockdown` **before** anything
changes, so it survives a restart:

```json
{"active": true, "reason": "mass_join", "started_by": null,
 "started_at": "…", "until": "…", "channel_ids": [1, 2],
 "invites_paused": true, "previous_invites_until": null}
```

`reason` is a detection id or `manual`. A lockdown Discord refused entirely is
not recorded and not announced. A channel that could not be reopened is counted
in the lift report and can be reopened with `/unlock`.

### Dashboard lift

`moddy:tasks` `raid_lockdown_lift` with `{user_id, request_id}`. The bot runs the
`discord_automod.lockdown_lift` action as that member (Manage Server) and
answers on `moddy:dashboard`:

```json
{"type": "raid_lockdown_lift_result", "guild_id": "…", "request_id": "…",
 "ok": true, "reopened": 12, "failed": 0}
```

`error` when refused: `guild_not_found`, `forbidden`, `member_perms`,
`lockdown_none`, `bot_perms`, `unavailable`.

## Permissions

`Manage Server` (create the rules, receive their executions, pause invites) and
`Moderate Members` (timeouts). A kick or ban action (rule or step) also needs
that permission, checked when saving. A filter needs `Manage Messages`. The anti-raid adds `Kick Members` (a kick reaction or
kicking new joins) and `Manage Roles` (closing channels), also checked when
saving, and needs to write in the alert channel.

## Stored config (dashboard contract)

`guilds.data.modules.discord_automod`:

```json
{
  "alert_channel_id": 123,
  "exempt_role_ids": [456],
  "exempt_channel_ids": [],
  "protections": {
    "words": {"enabled": true, "words": ["..."], "allowed": [], "partial": false,
              "anti_bypass": true, "message": null, "action": "mute",
              "duration_seconds": 600, "exempt_role_ids": [], "exempt_channel_ids": []},
    "mentions": {"enabled": true, "limit": 6, "raid_protection": true, "action": "delete"}
  },
  "filters": {
    "flood": {"enabled": true, "messages": 6, "seconds": 5, "action": "mute",
              "duration_seconds": 600, "exempt_role_ids": [], "exempt_channel_ids": []},
    "caps": {"enabled": false, "percent": 70, "min_length": 10, "action": "warn"}
  },
  "escalation": {
    "window_minutes": 60,
    "steps": [{"id": "at3", "count": 3, "action": "mute", "duration_seconds": 3600}]
  },
  "antiraid": {
    "mass_join": {"enabled": true, "joins": 10, "seconds": 10, "action": "lockdown"},
    "young_accounts": {"enabled": false, "joins": 5, "seconds": 60, "action": "kick",
                       "max_age_days": 7},
    "suspicious": {"enabled": false, "joins": 5, "seconds": 60, "action": "alert"},
    "lockdown": {"minutes": 30, "pause_invites": true, "lock_channels": true,
                 "kick_new_joins": false},
    "ping_role_id": null
  }
}
```

A write from the dashboard must send `module_updated`, as for other modules, so
the rules follow. `guilds.data.discord_automod.rules` belongs to the bot.

Actions: `discord_automod.get_config`, `.configure` (risk high), `.set_state`,
`.lockdown_start` and `.lockdown_lift` (Manage Server, risk high).
