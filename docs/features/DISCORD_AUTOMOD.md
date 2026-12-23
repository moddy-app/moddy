# Discord AutoMod (`discord_automod`)

Sets up **Discord's built-in AutoMod** from `/config`, and sanctions members who
keep being blocked. Discord blocks the message before anyone sees it.

This is not [Automod](AUTOMOD.md) (`automod_ai`, Moddy's own AI moderation).
The two modules share nothing and can run together.

## Files

| File | Role |
|---|---|
| `nativeautomod/rules.py` | Pure: protections, stored config, rule contents |
| `services/discord_automod_service.py` | Writing the rules, escalation |
| `modules/discord_automod.py` | Module, `CONFIG_SCHEMA`, hooks |
| `modules/configs/discord_automod_config.py` | `/config` screens |
| `cogs/module_events.py` | `on_automod_action` listener |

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

## Permissions

`Manage Server` (create the rules, receive their executions) and
`Moderate Members` (timeouts). A kick or ban step also needs that permission,
checked when saving.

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
  }
}
```

A write from the dashboard must send `module_updated`, as for other modules, so
the rules follow. `guilds.data.discord_automod.rules` belongs to the bot.

Actions: `discord_automod.get_config`, `.configure` (risk high), `.set_state`.
