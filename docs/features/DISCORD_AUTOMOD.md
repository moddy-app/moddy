# Discord AutoMod (`discord_automod`)

Sets up **Discord's built-in AutoMod** from `/config`, sanctions members who
keep being blocked, and watches arrivals for raids (**anti-raid** and
**lockdown**). Discord blocks the message before anyone sees it.

This is not [Automod](AUTOMOD.md) (`automod_ai`, Moddy's own AI moderation).
The two modules share nothing and can run together.

## Files

| File | Role |
|---|---|
| `nativeautomod/rules.py` | Pure: protections, stored config, rule contents |
| `services/discord_automod_service.py` | Writing the rules, escalation |
| `modules/discord_automod.py` | Module, `CONFIG_SCHEMA`, hooks |
| `modules/configs/discord_automod_config.py` | `/config` screens |
| `cogs/module_events.py` | `on_automod_action` and join listeners |
| `nativeautomod/antiraid.py` | Pure: anti-raid config and detections |
| `services/antiraid_service.py` | Joins, kicks, lockdown, lift, alert card |
| `services/discord_automod_actions.py` | `lockdown_start` / `lockdown_lift` actions |
| `cogs/antiraid.py` | 30 s sweeper that lifts expired lockdowns |
| `utils/antiraid_views.py` | Alert and lifted cards, persistent lift button |

## Protections

One Discord rule each, named `Moddy · <name>` in the server language.

| Id | Discord trigger | What it blocks | Timeout |
|---|---|---|---|
| `words` | keyword | The server's words and phrases | yes |
| `invites` | keyword | Invites, except the allowed ones | yes |
| `links` | keyword | Links, except the allowed domains | yes |
| `scams` | keyword | Fake Nitro / Steam sites, IP grabbers | yes |
| `mentions` | mention_spam | Too many mentions, raid protection | yes |
| `spam` | spam | Discord's spam detection | no |
| `presets` | keyword_preset | Discord's word lists | no |
| `profiles` | member_profile | Names and bios with banned words | no |

`words` can also match inside other words, and with anti-bypass it adds regex
patterns matching look-alike characters and separators (`m3rde`, `m-e-r-d-e`),
keeping word boundaries so `concours` passes when `con` is banned.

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
chosen window (10 min to 7 days). Each step goes through
`services/sanction_service.apply_sanction`: case, audit log reason, private
message, Discord action, with Moddy as the moderator.

- Only blocks by Moddy's own rules count.
- Bots, the owner and members at or above Moddy's role are never sanctioned.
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
`Moderate Members` (timeouts). A kick or ban step also needs that permission,
checked when saving. The anti-raid adds `Kick Members` (a kick reaction or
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
              "anti_bypass": true, "message": null, "timeout_seconds": 600},
    "mentions": {"enabled": true, "limit": 6, "raid_protection": true}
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
