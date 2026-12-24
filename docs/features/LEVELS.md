# Levels

"Are you active?": members earn XP, go up in levels, get roles. XP is never
spent; it can only go down through inactivity (opt-in) or a staff edit. Works
without any other module. What earns XP and the guards against farming are
shared with the future Economy module: see [ACTIVITY.md](ACTIVITY.md).

| Piece | Where |
|---|---|
| Levels of a server | `core/levels/scale.py` (pure) |
| Picture of `/level` | `core/levels/card.py` (pure, Pillow) |
| Reaction emojis | `core/levels/reactions.py`, `assets/emojis/levels/` |
| Module (config, gains, roles, announcements, decay) | `modules/levels.py` |
| `/config` | `modules/configs/levels_config.py` |
| Actions | `services/levels_actions.py`: `levels.show`, `levels.leaderboard`, `levels.edit_xp`, plus `levels.get_config / configure / set_state` |
| Commands, hourly decay loop | `cogs/levels.py`: `/level`, `/levels add / remove / set`; `cogs/leaderboard.py`: `/leaderboard`, shared with [Economy](ECONOMY.md) |
| Views | `utils/levels_views.py`, `utils/leaderboard_views.py` |
| Data | `db/repositories/levels.py` (`bot.db.levels`) |

## The levels

The admins create them in `/config`: each level is a total of XP to reach, an
optional name and 0 to 5 roles. There is no formula. The number of a level is its place in the list
sorted by XP, so inserting one renumbers those above it.

- **Only a member's XP is stored**; the level is always computed
  (`Scale.level_for`). Changing the levels changes everybody's level at once,
  silently: no announcement, no role taken away.
- Roles of a new or changed level reach members already past it at their next
  XP gain: checked once per member after each config change or restart, so a
  role the staff removes by hand does not come back at every message.
- No level created: members earn XP, nobody levels up. "Start from an example"
  writes 10 editable levels without roles (`core/levels/scale.py::EXAMPLE`).
- After the last level, XP keeps counting for the leaderboard.

## Stored config: `guilds.data.modules.levels`

Absent keys take their default. Opt-in; gains are integers from 0 (off) to 10 000.

| Key | Default | Meaning |
|---|---|---|
| `sources.<key>` | see ACTIVITY.md | Amounts and guards of a source |
| `announce` | `["same"]` | Any combination of `same` (where the XP was earned), `channel`, `dm`, `reaction`; `[]` = silent |
| `announce_channel_id` | `null` | For `channel`; kept when it is unticked |
| `announce_message` | `null` | Text (1000 characters at most), `null` = Moddy's, in the server language. `{user}` `{username}` `{level}` `{level_name}` (`Level 7` without a name) `{xp}` `{server}` |
| `announce_card` | `false` | Adds the level card to the messages |
| `card_background` | `avatar` | `avatar` (blurred), `color`, `image` (table `level_card_images`) |
| `card_shade` | `medium` | How dark the image is made: `light`, `medium`, `strong` |
| `card_color` | `null` | RGB integer; `null` = role colour, else a colour of the picture. Lightened when too dark |
| `card_show` | all | Among `username`, `rank`, `total_xp` |
| `levels` | `[]` | `{xp, name, role_ids}`: `xp` integer from 1 to 100 000 000, unique; `name` 32 characters at most or `null`; 5 roles at most; 100 levels at most |
| `rewards_stack` | `true` | `false`: only the roles of the highest level that gives some are kept |
| `rewards_removed_on_drop` | `false` | Take the roles back when the level drops |
| `multipliers` | `[]` | `{role_id, multiplier}`; the best one applies, never the sum |
| `excluded_channel_ids`, `excluded_role_ids` | `[]` | A category excludes its channels, a channel its threads |
| `reset_on_leave` | `false` | Delete the XP of a member who leaves |
| `decay_enabled` | `false` | Inactivity loss |
| `decay_after_days` / `decay_amount` / `decay_unit` / `decay_floor_level` | 14 / 50 / `xp` / 0 | `decay_unit`: `xp` or `percent` (100 at most) |

`validate_config` is the authority. It refuses negative or inverted gains and
asks for Manage Roles or Manage Server only when rewards or invitations use them.

## Announcing a level

Each way is independent: a closed DM or a missing permission never costs the
others. `same` and `channel` pointing to one channel send one message. Several
levels at once are announced once. Staff edits are never announced; they do
update the reward roles.

- **DM**: through `bot.notifications`, service `levels`; reportable when the
  words are the server's.
- **Reaction**: only when the XP came from a message. Arrow; star
  from half of the levels; rocket for the last quarter; crown at the last one. Moddy finds
  these emojis by name in its application and **uploads the missing ones itself**
  from `assets/emojis/levels/*.png` (128 px, drawn from the `.svg` next to them).
  To replace one: change the files, then delete the old emoji in the developer portal.

## The card

1200 x 420 PNG, about 0.15 s in a thread. The ring is the progress. A name the
font cannot write falls back to the username; fancy letters become plain ones
and emojis are dropped. No avatar: the initial.

In messages the file is 1500 px wide, the last 300 transparent (`card.MARGIN`): Discord
has no size setting, it fits the file in 550 px, so the card shows 440 px wide. Same for
`/balance`. The preview in `/config` has no margin.

A server's background is cropped and stored as a JPEG of about 100 KB in
`level_card_images` (a Discord link would expire). `/config` shows the card
live. A dashboard must store the same thing: JPEG, 1200 x 420.

## Inactivity

Writing or talking in voice resets `last_activity_at`, even where nothing is
earned. The loop runs hourly; SQL makes sure a member loses at most once a day,
and days when Moddy was off are not caught up. Turning the loss on, or resuming
the module after a pause, restarts everybody's clock.

## Tables

- `member_levels (guild_id, member_id)`: `xp`, `present`, `last_activity_at`,
  `decayed_at`, `updated_at`. A member who left keeps the row with
  `present = FALSE`: out of the leaderboard, level back on return.
- `level_card_images (guild_id)`: `image`, `updated_at`.

## Known limits

- No dashboard page and no import from another bot yet.
