# Activity events

What members do, delivered to the modules that reward it. Used by
[Levels](LEVELS.md) and [Economy](ECONOMY.md). No module calls another one.

```
cogs/activity.py, bump listener, starboard  ->  bot.activity_rewards (core/activity/service.py)
    ->  on_activity(ActivityEvent) of every active module that has one
Levels  ->  on_level_up(LevelUp) of every active module that has one
```

The service is `bot.activity_rewards`: `bot.activity` is taken by discord.py.

## Sources (`core/activity/sources.py`)

| Key | Settings (default guard) | Default in Levels | Guards |
|---|---|---|---|
| `message` | `min`, `max`, `cooldown` (60 s) | 10 to 20 | Cooldown per member |
| `voice` | `min`, `max` | 5 to 10 per minute | Nothing when alone, muted, or everyone else is deafened; bots do not count, nor the AFK channel |
| `reaction` | `amount`, `cooldown` (60 s) | off | Never one's own message, once per message, messages under 7 days |
| `invite` | `amount`, `stay_days` (3), `account_days` (7) | off | Once per invited person, never someone who came before; checked hourly. Needs Manage Server |
| `boost` | `amount`, `renew_days` (30) | 500 | Once until the delay is over |
| `bump` | `amount` | 100 | With Bump Reminder only |
| `starboard` | `amount` | 100 | With Starboard only, once per message, to its author |
| `counting` | `amount`, `cooldown` (0 s) | off | With Counting only, one gain per right number |

A source with a `module` is offered in `/config` only while that module is active.

## Adding a source

1. One `Source(...)` line in `SOURCES`.
2. `activity.sources.<key>.name / .description` and
   `modules.levels.config.sources.detail.<key>` in the 5 locales.
3. One emission: `bot.activity_rewards.emit(ActivityEvent(...))`, or
   `emit_later(bot, key, guild, user_id, ...)` from a feature that only has an id
   (safe in a mini-bot: it does nothing there).
4. Its default in `DEFAULT_AMOUNTS` of `modules/levels.py` and `modules/economy.py`
   (in Oddies only what `core/economy/money.py::ODDIES_AMOUNTS` lists: nothing a server controls).

The panel, the validation and the guards follow from the declaration.

## Writing a module that rewards activity

`wants_activity(source) -> bool`, `on_activity(event)`, and
`config["sources"]`. Call `bot.activity_rewards.accept(MODULE_ID, event, settings)`
before paying: it applies the cooldown and takes one-time gains, per module.

## Tables (`bot.db.activity`)

- `activity_claims (guild_id, module_id, source, ref)`: gains given once.
- `activity_invites (guild_id, member_id)`: `inviter_id`, `joined_at`, `left_at`.

Reactions already rewarded are kept in Redis for 7 days.

## Known limits

- A bump handled by the Bump Reminder **mini-bot** earns nothing: it runs in
  another process.
- Two people joining through different invites between two reads of the counters
  cannot be told apart: nobody is rewarded, rather than the wrong person.
