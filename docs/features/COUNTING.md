# Counting

Members count up together in one channel: one number per message, never twice
in a row by the same member. Module `counting`, opt-in (`/config` → *Counting*).
Ticket MDY-244: the game of Manage ("Infini"), played the same way.

## The game

| Message in the counting channel | What happens |
|---|---|
| The next number, by someone else than the last | Moddy posts `@member : N` in its place and deletes the message |
| Anything else: wrong number, twice in a row, talk, image | The message is deleted, the count does not move |
| A typed Moddy command (`!counting`) | Left alone |

- The count is never reset and there is no record apart from it.
- The posted number takes the colour of the member's name; every hundredth one
  is yellow, with a trophy. It never pings.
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

## `/counting`

The leaderboard of Manage's `/topinfini`. Also `!counting`, `!topcount`,
`!topinfini`. Public card: server name and icon, participants, last number, the
ten best counters, your position and who asked. Published only where the module
is active.

## Taking over another game

`/config` → *Counting* → **Set** asks for the last number counted (Manage: the
last number of Infini). Scores per member are not imported: the leaderboard
starts empty.

## Stored config (`guilds.data.modules.counting`)

```json
{
  "channel_id": 123,
  "milestones": [{"count": 100, "role_id": 456}]
}
```

Schema: `modules/counting.py::CountingSchema`. The module is on when
`channel_id` is set. Deleting the config keeps the count and the scores. The
dashboard has its page (backend: `app/modules/specs/counting.py`).

## Data

| Table | Content |
|---|---|
| `counting_state` | One row per server: `current`, `last_user_id` |
| `counting_scores` | `(guild_id, user_id)`: `count` |

`/privacy` exports both; erasing *activity* deletes the scores and removes the
name from the state (the server keeps its count).

## Permissions

View channel, send messages and Manage Messages in the channel; Manage Roles
only with milestones.

## Actions

`counting.show` (anyone), `counting.set_count` (Manage Server), and the generic
`counting.get_config` / `configure` / `set_state`.

## Code

`core/counting/rules.py`, `db/repositories/counting.py`, `modules/counting.py`,
`services/counting_actions.py`, `cogs/counting.py`, `utils/counting_views.py`,
`modules/configs/counting_config.py`, `tests/test_counting.py`.
