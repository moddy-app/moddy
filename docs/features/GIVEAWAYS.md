# Giveaways

A prize drawn among the members who click **Enter** under a message. Module
`giveaways`, opt-in (`/config` → *Giveaways* → Save). Ticket MDY-243, taken
over from Manage's giveaways.

## Commands

For Manage Server, or one of the manager roles set in `/config`. Published only
where the module is active. In text: `!giveaway create 2d Nitro winners:2`.

| Command | What it does |
|---|---|
| `/giveaway create` | Prize, duration (1 min – 60 days), winners (1–20), channel, conditions |
| `/giveaway end` | Draws now |
| `/giveaway reroll` | Draws new winners of an ended giveaway (default 1); nobody wins twice |
| `/giveaway pause` / `resume` | Closes the entries; the time paused is given back |
| `/giveaway delete` | Removes the giveaway and its message, no draw |
| `/giveaway list` | Running and paused giveaways (anyone) |

25 giveaways at most at once per server. There is no edit: delete and create
again.

## Conditions

All optional, checked when the member enters **and again at the draw**: one or
two required roles (all, or `any_role`), a forbidden role, a bonus role with
2–10 chances, messages sent since the start, numbers counted in the counting
channel (all time, `counted`; needs the Counting module), account age, time on the server,
a maximum number of entries. A refused click lists every condition not met.

A second click on **Enter** leaves the giveaway.

## Draw

A 15 s sweeper draws what is due, so a restart delays a draw, never loses it:

- the draw is claimed (`status = drawing`) first; a claim older than 2 minutes
  is taken again;
- the announcement is marked (`announced`); an ended giveaway not announced is
  announced after a minute;
- an unavailable server is retried; a lost channel is announced nowhere and not
  retried;
- winners who left, or no longer meet the conditions, are skipped.

The card is rewritten with the winners, a message in the channel pings them,
and each one gets a private message (`dm_winners`), reportable since the prize
is a member's own words. All in the server language.

A giveaway already posted goes on to its draw when the module is paused or its
configuration deleted; only the commands disappear.

## Stored config (`guilds.data.modules.giveaways`)

```json
{"manager_role_ids": [123], "dm_winners": true}
```

Schema: `modules/giveaways.py::GiveawaysSchema`.

## Data

| Table | Content |
|---|---|
| `giveaways` | One row per giveaway, purged 60 days after it ends |
| `giveaway_entries` | `(giveaway_id, user_id)` |
| `giveaway_messages` | Messages counted since the start, only for giveaways asking for them |

Messages are counted in memory and written every 15 s: a crash loses at most
that. `/privacy` exports entries, counts, giveaways hosted and won; erasing
*activity* deletes entries and counts.

## Permissions

View channel, send messages, read history in the channel of each giveaway.

## Actions

`giveaways.create` / `end` / `reroll` / `pause` / `resume` / `delete` (checked
by the handler: Manage Server or manager role), `giveaways.list`,
`giveaways.enter` (the button), and `giveaways.get_config` / `configure` /
`set_state`.

## Not done yet

The dashboard and backend screens.

## Code

`core/giveaways/rules.py`, `db/repositories/giveaways.py`,
`modules/giveaways.py`, `services/giveaway_service.py`,
`services/giveaway_actions.py`, `cogs/giveaways.py`, `utils/giveaway_views.py`,
`modules/configs/giveaways_config.py`, `tests/test_giveaways.py`.
