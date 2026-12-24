# Mass actions

One action applied to many people: give or take a role, lift every ban, ban or
kick a list. Built for very long runs: rate limits, restarts and a Stop button
are part of the design.

| Command | Does | Who | Permission Moddy needs |
|---|---|---|---|
| `/mass add-role`, `/mass remove-role` | a role, for a list or the whole server | Manage Roles | Manage Roles |
| `/mass unban-all` | lifts every ban | server owner | Ban Members |
| `/mass ban` | bans a list, on the server or not | server owner | Ban Members |
| `/mass kick` | kicks a list | server owner | Kick Members |

"Server owner" means nobody else, not even an administrator (`mass_owner_only`). Giving a role
that holds moderation or management permissions (`SENSITIVE` in `core/massactions/core.py`) is for the
owner too (`mass_role_sensitive`). The rule is `_owner_needed` in `services/mass_actions.py`,
checked at the preview, at the start and for Stop.

Everything is under `/mass`, and every action takes an optional `reason` (audit log).
Discord takes one default permission for a whole group: Manage Roles. Those who have it see the
owner-only actions too, and are refused with a private message.

`target` of the two role actions: a list, the whole server, humans, bots, members with / without
a role (`filter_role`). Ban and kick only take a list, on purpose: a stolen
account must not empty a server in one command. There is no mass mute.

A list is mentions and / or ids. Without `members`, a form opens (25 members to pick
and / or a pasted list). Contradictory options are refused, never ignored.

## Files

| File | Role |
|---|---|
| `core/massactions/core.py` | pure rules: kinds, targets, pasted lists, `Pacer` |
| `services/mass_action_service.py` | `build_plan` (reads only), `PlanStore`, `MassActionRunner` (`bot.mass_actions`) |
| `services/mass_actions.py` | the actions: `mass.preview`, `mass.<kind>`, `mass.stop` (humans only) |
| `utils/mass_action_views.py` | preview, live checklist, result, form, buttons |
| `cogs/mass_actions.py` | commands, 30 s loop that continues interrupted actions |
| `db/repositories/mass_actions.py` | table `mass_actions` |

## Flow

1. **Preview** (private). Nothing is changed. **One card for every action**: same title,
   same lines in the same order (action, target, people concerned, nothing to change, left
   out, not found, reason), same warning, same buttons. A new action adds a value, never a
   line. The only extra is a warning when the role to add grants moderation permissions.
   Nobody concerned: same card, Start disabled. Up to 20,000 members come from one gateway request;
   above, they are read page by page, so the server is never whole in memory. An
   incomplete list is refused.
2. **Confirmation.** The button carries the plan's token: 14 minutes, its author only,
   lost on a restart ("run the command again"). Rights and role position are checked again.
3. **Progress** (public message, server language): the checklist of
   [STEP_CHECKLIST.md](../guides/STEP_CHECKLIST.md), cut in 5 equal parts from 100
   people, with the estimated end once the speed is measured. If the message cannot be
   posted, nothing starts: it carries the Stop button.
4. **Result** on the same message. After 10 minutes or more, the moderator is also pinged.

One action at a time per server (unique `guild_id`).

## Rate limits

- One request at a time per action; `Pacer` keeps **all** actions together at 10
  requests / s, a fifth of Discord's global limit.
- discord.py follows the limit of each route from the response headers. The real speed is
  Discord's: it does not document the limit of role changes, so the estimate is measured,
  never promised.
- 429 that discord.py gives up on, 5xx, network: retried after 5, 10, 20, 40 s. Three
  people in a row lost that way: the action is put down, none of them is counted as
  failed, and the loop takes it up again.
- Five 403 in a row: stopped (Discord allows 10,000 invalid requests per 10 minutes for
  the whole bot). Lost permission, deleted or raised role are read from the cache first.
- Bans go by 200 (`bulk_ban`) when Moddy also has Manage Server, one by one otherwise.
  Discord's cap on bans of people outside the server (30035) stops the action.

## Restart

The row holds the exact confirmed targets and the position, saved every 5 s (after each
ban, so a case is not recorded twice). `runner` + `heartbeat_at` are a lease: on shutdown
it is released and the next process continues within 30 s; after a crash, within about
90 s. Two processes never work on the same row. At worst a few seconds of role changes
are replayed, which changes nothing on Discord.

## Stop

Whoever could have started the action, not only its author. Takes effect between
two people (or during a wait). What was done stays.

## Cases and logs

- Ban: one case per person, in the moderator's name, grouped. Unban: active ban cases
  are revoked in the moderator's name. `cogs/case_sync.py` ignores the matching audit
  entries (`bot._moddy_initiated_sanctions`). No direct message is sent.
- Server logs: role changes and `/mass unban-all` write **one** entry at the end (count, role,
  moderator, reason) instead of one per person (`LogService.mute_bulk`). Bans and kicks
  by list keep their individual entries.
- `action_runs` keeps who started and stopped what.
