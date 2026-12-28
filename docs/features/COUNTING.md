# Counting

Members count up together in one channel: one number per message, never twice
in a row by the same member. Module `counting`, opt-in (`/config` → *Counting*).
Ticket MDY-244: the game of Manage ("Infini"), played the same way.

## The game

| Message in the counting channel | What happens |
|---|---|
| The next number, by someone else than the last | Moddy posts the number and its author in its place and deletes the message |
| Anything else: wrong number, twice in a row, talk, image | The message is deleted, the count does not move |
| A typed Moddy command (`!counting`) | Left alone |

- The count is never reset and there is no record apart from it.
- The posted card is blue; every hundredth number is yellow with a trophy; the
  number that reaches the server goal is green with a flag and says so. It never
  pings.
- Only `12` counts: no `12!`, `1 000`, sums or other digit sets.
- If Moddy cannot post the number, the member's message stays: it is the number.
- Messages Moddy deletes here are not written to the server logs
  (`LogService.mute_deletions`), or every number would be one entry.
- Bots and webhooks are ignored.
- One server counts one message at a time (a per-guild lock around the database
  and the post), so the channel reads in order.
- The line is written in the server language.

## Milestone roles

Up to 10 pairs *numbers counted → role*. The role is given at the moment the
member's score reaches the number. Manage Roles and the role hierarchy are
checked when the config is saved; a role that cannot be given is skipped.

## Server goal

An optional number the server wants to reach (`goal`, set from a modal). The
leaderboard shows a progress bar towards it, never `100 %` before it is reached.

## Weekly leaderboard and role of the week

A week starts on **Monday 00:00 UTC**. Scores of the week are kept apart
(`counting_weekly`, the last 4 weeks). What goes by week carries the calendar icon
(`utils/counting_icons.py`, uploaded to the app by itself).

With `weekly_role_id` set, a task running every 10 minutes gives the role to
whoever counted the most the week before, takes it back from the previous winner
and announces it in the counting channel:

- the week is claimed in the database first, so a restart announces it once;
- nothing is claimed while the role cannot be given (permission, hierarchy): it
  is tried again;
- a winner who left is passed over, among the five best;
- a week without a number takes the role back and announces nothing;
- the role cannot also be a milestone role (it is taken back every week).

## Levels and Economy

Each right number is the activity `counting` (`docs/features/ACTIVITY.md`): XP,
Oddies' server currency or both, set in the *Gains* of the Levels and Economy
modules. Off by default, with an optional delay between two rewarded numbers.

## Giveaways

`/giveaway create counted:100` asks for that many numbers counted since the
start (`docs/features/GIVEAWAYS.md`).

## `/counting`

The leaderboard of Manage's `/topinfini`. Also `!counting`, `!topcount`,
`!topinfini`. Public card: server name and icon, participants, last number, the
goal, the ten best counters and your position. Two buttons switch between *all
time* and *this week* (only for who ran the command; they survive a restart).
Published only where the module is active.

`/counting member:@name` shows one member: numbers counted and rank, all time
and this week, and the progress towards the next milestone role.

## Taking over another game

`/config` → *Counting* → **Set** asks for the last number counted (Manage: the
last number of Infini). Scores per member are not imported: the leaderboard
starts empty.

## Stored config (`guilds.data.modules.counting`)

```json
{
  "channel_id": 123,
  "milestones": [{"count": 100, "role_id": 456}],
  "goal": 10000,
  "weekly_role_id": 789
}
```

Schema: `modules/counting.py::CountingSchema`. The module is on when
`channel_id` is set. Deleting the config keeps the count and the scores. The
dashboard has its page (backend: `app/modules/specs/counting.py`).

## Data

| Table | Content |
|---|---|
| `counting_state` | One row per server: `current`, `last_user_id`, `week_awarded`, `week_winner_id` |
| `counting_scores` | `(guild_id, user_id)`: `count` |
| `counting_weekly` | `(guild_id, week, user_id)`: `count` |

`/privacy` exports the three; erasing *activity* deletes the scores (weekly ones
too) and removes the name from the state (the server keeps its count).

## Permissions

View channel, send messages and Manage Messages in the channel; Manage Roles
only with milestones or the role of the week.

## Actions

`counting.show` (anyone; `member_id`, `period` `total` / `week`),
`counting.set_count` (Manage Server), and the generic
`counting.get_config` / `configure` / `set_state`.

## Code

`core/counting/rules.py`, `db/repositories/counting.py`, `modules/counting.py`,
`services/counting_actions.py`, `cogs/counting.py`, `utils/counting_views.py`,
`modules/configs/counting_config.py`, `tests/test_counting.py`.
