# Tickets — support tickets with panels, categories and per-role permissions

> Server module `tickets`. Configured in `/config` → **Tickets**, used through
> a **panel** message and the `/ticket` command group.

---

## Table of contents

1. [The three levels](#the-three-levels)
2. [Files](#files)
3. [Limits (free / premium)](#limits-free--premium)
4. [Configuration schema](#configuration-schema)
5. [The permission model](#the-permission-model)
6. [The claim system](#the-claim-system)
7. [Channel permissions, escalation and closure](#channel-permissions-escalation-and-closure)
8. [The ticket message](#the-ticket-message)
9. [Pings](#pings)
10. [Automatic follow-up](#automatic-follow-up)
11. [The staff thread](#the-staff-thread)
12. [The `tickets` table](#the-tickets-table)
13. [Actions](#actions)
14. [Modmail (tickets by DM)](#modmail-tickets-by-dm)
15. [Membership changes](#membership-changes)
16. [Module settings](#module-settings)
17. [Transcripts](#transcripts)
18. [Closure detection](#closure-detection)
19. [Ratings](#ratings)
20. [The ticket log](#the-ticket-log)
21. [Slash commands, published per guild](#slash-commands-published-per-guild)
22. [Persistence](#persistence)
23. [i18n](#i18n)
24. [Backend / dashboard contract](#backend--dashboard-contract)
25. [Extending the module](#extending-the-module)

---

## The three levels

Keeping these apart is what keeps the rest simple.

| Level | What it is | Where it lives |
|---|---|---|
| **Panel** | One message in a public channel, with its own title, description, colour, and either **buttons** or a **dropdown**. | `guilds.data.modules.tickets.panels[]` |
| **Category** | One entry inside a panel — the button or dropdown option a member clicks. Decides *where* the ticket opens, *who* may open it, *what* each staff role may do in it, its *language* and its *messages*. | `panels[].categories[]` |
| **Ticket** | The channel a member ends up in. | the `tickets` table |

A guild can have several panels; each panel has its own categories. A category
that has no destination category, or that is paused, simply does not appear on
the panel — and a panel with nothing left to click is taken down rather than
left up with dead buttons.

---

## Files

Modmail: `services/modmail_service.py` (relay, routing), `utils/modmail_views.py` (DM
cards and pickers), `cogs/modmail.py` (gateway events), `db/repositories/modmail.py` (links).

```
modules/tickets.py                      Config schema, limits, permission model,
                                        status dots, panel posting/refresh.
                                        No ticket action.
services/ticket_service.py              Every ticket verb (bot.tickets).
utils/ticket_views.py                   Panel, ticket message, closing card,
                                        close request, escalation notice, claim
                                        notice, participants modal, DMs.
cogs/tickets.py                         /ticket group + channel cleanup and
                                        staff-thread guard listeners.
db/repositories/tickets.py              The tickets table.
services/ticket_transcript_service.py   Exports a closing ticket's conversation
                                        (bot.ticket_transcripts).
services/ticket_closure_detector.py     Spots a finished conversation and offers
                                        the closure (bot.ticket_closure).
core/tickets/follow_up.py               Automatic follow-up: limits, greetings, prompt.
services/ticket_follow_up.py            Nudges, closes, pings the staff on a real
                                        answer (bot.ticket_follow_up).
services/data/ticket_closure_references.json
                                        The closing-intent reference phrases
                                        (5 languages) embedded to score against.
utils/compression.py                    zstd/zlib, one codec decision.
utils/ticket_rating_views.py            The rating modal, the DM button, the
                                        "rate it" prompt.
utils/ticket_stats_views.py             The /ticket stats cards.
db/repositories/ticket_transcripts.py   The transcript archive.
db/repositories/ticket_ratings.py       The ratings and their aggregates.
modules/configs/tickets_config.py       /config root: the panel list, and the
                                        module-wide settings screen.
modules/configs/tickets_panel_config.py /config: one panel.
modules/configs/tickets_category_config.py
                                        /config: one category + its permissions.
tests/test_tickets.py                   Schema, permissions, overwrites, screens, i18n.
tests/test_ticket_transcripts.py        Compression, export, closure detection,
                                        settings, membership changes.
tests/test_ticket_ratings.py            The modal, the DM button, the stats cards.
```

The split between `modules/tickets.py` (configuration) and
`services/ticket_service.py` (actions) is deliberate: the config surface and the
runtime surface can then be read, changed and tested separately, and neither
grows a dependency on the other's state.

---

## Limits (free / premium)

| | Free | Premium |
|---|---|---|
| Panels per server | **3** | **10** |
| Categories per panel | **5** | **15** |

Constants: `FREE_MAX_PANELS`, `PREMIUM_MAX_PANELS`, `FREE_MAX_CATEGORIES`,
`PREMIUM_MAX_CATEGORIES` in `modules/tickets.py`.

`get_limits(bot, guild_id)` reads premium **at the moment of the action**, never
from a rendered panel — a config screen can sit open for hours and a stale
render must never be an entitlement (see [PREMIUM.md](../guides/PREMIUM.md)). A failed
premium lookup falls back to the **free** quota: an outage must not silently
hand out the premium one.

Discord's own ceilings cap the plan on top of that:
`max_categories_for_style(style, limit)` returns at most 15 for a button panel
(three rows of five) and 25 for a dropdown.

The limit is enforced in three places, on purpose: the **Add** button is
disabled at the cap, the click re-checks it against a fresh read, and
`validate_config` rejects an over-quota config however it arrived — including
straight from the dashboard.

---

## Configuration schema

Stored in `guilds.data.modules.tickets`. Everything that reads it goes through
`normalize_config()`, so a config written by the dashboard, an old one missing a
key added later, and one just built by `/config` all come out identical.

```jsonc
{
  "panels": [
    {
      "id": "p_a1b2c3",            // generated, stable, used in custom_ids
      "name": "Support",           // internal name (config screens only)
      "channel_id": 123,           // where the panel message is posted
      "message_id": 456,           // the posted message — written by the bot
      "title": "Need help?",       // shown to members (falls back to name)
      "description": "Pick a category below",
      "accent_color": 5793266,     // 0xRRGGBB
      "style": "buttons",          // "buttons" | "select"
      "placeholder": "Choose…",    // dropdown placeholder ("select" only)
      "enabled": true,
      "categories": [
        {
          "id": "c_d4e5f6",
          "name": "General support",   // button label / option label
          "emoji": "<:support:123>",   // optional
          "description": "Anything else",  // dropdown option description
          "button_style": "primary",   // primary | secondary | success | danger
          "discord_category_id": 789,  // where the ticket channel is created
          "allowed_role_ids": [],      // empty = everyone
          "denied_role_ids": [],
          "ping_role_ids": [],         // mentioned when a ticket opens
          "ping_staff_roles": true,    // …and so are the roles that can see it
          "permissions": {             // role id (string) -> permissions
            "111": ["view", "close", "claim", "staff_thread"],
            "222": ["admin"]
          },
          "open_message": "…",         // the WHOLE pinned message
          "close_message": "…",        // closing DM by default, or the
                                        // closing card if keep_channel_on_close is on
          "buttons": ["close", "claim", "escalate",
                      "staff_thread", "participants"],
          "claim_enabled": true,       // the claim system, per category
          "claim_lock": false,         // only the claimer answers
          "name_format": "ticket-{number}",
          "follow_up_enabled": false,  // see Automatic follow-up
          "follow_up_on_claim": false, // the wait starts with the claim
          "follow_up_delay": 1440,     // minutes, 5..10080
          "follow_up_attempts": 3,     // 2..10
          "max_open_per_user": 1,
          "enabled": true
        }
      ]
    }
  ]
}
```

**Snowflakes may arrive as strings** — JSON has no 64-bit integer, so the
dashboard writes them as text. `normalize_config` parses them back; never
compare a raw stored id to a `discord.Object.id` without going through it.

`permissions` keys are **strings** for the same reason.

### Placeholders

Usable in `open_message` / `close_message`: `{user}` `{username}`
`{display_name}` `{server}` `{category}` `{number}` `{ticket}`.

Usable in `name_format`: `{number}` (zero-padded to 4) `{username}`
`{display_name}` `{category}`.

`render_text()` substitutes them with plain `str.replace`, **not**
`str.format` — an admin who types a stray `{` would otherwise blow up the
message for everyone.

`buttons` is the list of controls the ticket message carries, out of `close`,
`claim`, `escalate`, `staff_thread`, `participants`, `nudge` and `close_request`. An
**empty list is a real answer** (everything in the "…" menu) and is stored as such; only a
*missing* key falls back to `DEFAULT_TICKET_BUTTONS` — which is these
minus `close_request`. **An action that is left out is not lost**: it moves to the
"…" menu after the buttons (see [The ticket message](#the-ticket-message)).

### Defaults are offered, not hidden

Every field that has a default — the opening and closing messages, the panel
title and description — opens **pre-filled with the wording that would be used
anyway** (`default_open_message()`, `default_close_message()`,
`default_panel_title()`, `default_panel_description()`). An admin should be
editing the message their members will read, never guessing at it in front of
an empty box. An existing value always wins over the default.

`default_open_message()` substitutes its `{icon}` with `str.replace` rather
than passing it to `t()`: `t()` runs `str.format` over the whole string as soon
as it gets one kwarg, which would eat the `{number}` / `{user}` placeholders
the admin is meant to keep.

The two ticket messages are pre-filled in the **server** language, not the
admin's: those words are what the member reads. Only the labels around them
follow the admin.

---

## The permission model

Ten permissions, granted **per role, per category**:

| Key | What it allows |
|---|---|
| `view` | See and talk in the tickets of this category |
| `close` | Close a ticket (and reopen it, when `keep_channel_on_close` kept the channel) |
| `claim` | Take a ticket in charge, and release your own |
| `unclaim_others` | Take a ticket off the agent holding it |
| `staff_thread` | Open and join the private staff thread |
| `rename` | Rename the ticket channel |
| `move` | Move the ticket to another category |
| `participants` | Add and remove members and roles |
| `stats` | Read this category's handling ratings (`/ticket stats`) |
| `admin` | Everything above — **and keeps access after an escalation** |

`claim` and `unclaim_others` are deliberately separate. Releasing your own
ticket is part of holding it; taking a case off a colleague is a different
decision, and one an agent should not be able to make. `admin` expands to
both, so a responsible needs nothing extra.

Resolution (`member_permissions(member, category, ticket)`), in this order:

1. A **guild administrator** always has everything.
2. Each of the member's roles contributes what it was granted;
   `admin` expands to the full set.
3. The ticket **owner**, and anyone added to the ticket by hand (member or
   role), always gets `view` — and nothing else. That mirrors the channel
   overwrites exactly: someone who can read the ticket but whom the permission
   model claims cannot see it would be refused the actions open to everyone in
   it. Closing your own ticket is the server's decision (grant `close` to a
   members role for that); *asking* for it needs no permission at all.

### Who may open a ticket

`can_open(member, category)`:

- A **denied** role always wins — over an allowed role, and over being a guild
  administrator. A deny list that could be walked past would be a trap.
- An **empty allow list means everyone**, which is what an admin expects from a
  field they never filled in.
- Otherwise the member needs one of the allowed roles (guild administrators pass).

---

## The claim system

Optional, per category (`claim_enabled`). It answers one question a support
team asks constantly: *who is on this?*

### One button, three outcomes

`TicketService.toggle_claim` is what the **Claim** button runs, and who is
clicking decides what happens:

| State | Clicker | Result |
|---|---|---|
| Unclaimed | holds `claim` | they take it |
| Claimed by them | — | they release it (a mis-click undoes itself) |
| Claimed by someone else | holds `unclaim_others` | released |
| Claimed by someone else | does not | refused, naming the holder |

`/ticket claim` and `/ticket unclaim` say which one they mean instead of
toggling — same methods underneath, so they cannot drift from the button.

An **escalated** ticket can only be claimed by a role holding `admin`
(`claim_permission()`): letting a plain agent claim it back would undo the
escalation through the side door.

### The coloured dot in the channel name

A claimed ticket is readable from the channel list: `🟢〡ticket-0003`.

| Dot | State |
|---|---|
| 🔴 | open, nobody on it |
| 🟡 | waiting for the member ([automatic follow-up](#automatic-follow-up) running) |
| 🟢 | claimed |
| 🟣 | escalated |
| ⚫ | closed |

These five are the **only** Unicode emojis Moddy uses outside country flags
(CLAUDE.md rule 3), and not by choice: a Discord channel name cannot carry a
custom emoji. A category with `claim_enabled: false` only ever shows 🟡: the
other colours read as a scale, which means nothing without claiming.

The dot is a *prefix*, stripped before a new one is applied
(`strip_status_prefix` / `apply_status_prefix`), so a ticket that changes hands
ten times still carries exactly one. `/ticket rename` and `move_ticket` go
through the same helpers, so neither drops it.

`sync_status_prefix()` fires the rename **in a background task**. Discord
allows two channel renames per ten minutes; a busy ticket claimed, released and
re-claimed would otherwise make the click wait out the rate limit while
discord.py sleeps on the request. The claim is already stored and its
permissions already applied — the name catching up late is the cheap half.
One rename runs per channel and always ends on the last state, so the states that
come and go while it waits do not spend the budget.

### `claim_lock`

With `claim_lock` on, a claimed ticket lets only the claimer, the roles holding
`admin`, the opener and the manually added people **speak**. Every other staff
role keeps `view_channel` and loses `send_messages`: a locked ticket is not a
private one, and the rest of the team must still be able to read it.

The lock only bites once somebody actually holds the ticket — an unclaimed
ticket nobody may answer would be a dead end.

The claimer's own member-level overwrite is written **last**, because it has to
outrank the role overwrite that just muted them.

---

## Channel permissions, escalation and closure

`TicketService.build_overwrites()` rebuilds the **whole** overwrite map from
scratch on every change rather than patching it. That is what keeps escalation,
closure and participant edits from drifting into states nobody can explain.

### Bot permissions (no Administrator, no Moddy role)

Moddy never needs `Administrator`, and never looks a role up by name: it works
with only what `@everyone` and its own invite grant. Discord answers
`50013 Missing Permissions` to any channel create/edit whose overwrites
**allow or deny** a permission the bot does not hold itself, so
`TicketService.safe_overwrites()` wraps `build_overwrites()` and **clamps every
overwrite** (`clamp_overwrites`) to `grantable_permissions()`: what the bot
holds **both** at guild level **and** in the destination category. Discord
checks a channel *create* against guild-level permissions and an *edit*
against the guild or the parent, so a bit the category alone grants the bot
(e.g. `manage_messages` on the category only) would make the create fail with
50013 — and Administrator, which bypasses the check, would look like the fix.
The core-permission check itself still reads the category
(`bot_permissions_for`; guild-level when there is no category). Staff bits the
bot lacks (e.g. `manage_messages`) simply drop out; the ticket still opens. A
refused create is logged with Discord's code and text
(`[Tickets] Channel creation refused in guild …`).

**The destination category's own permissions win over the server's.** Without
Administrator, a category hidden from `@everyone` (or denying
`manage_channels` / `manage_roles`) strips them from Moddy *in that category*
even when its role holds everything server-wide — and Discord then refuses the
create (verified on a real server: `403 50013`, bot with Manage Channels +
Manage Roles server-wide, category hidden from `@everyone`). The fix is to
allow Moddy's role **on the category** (View Channel, Manage Channels, Manage
Permissions); never Administrator. So:

- `/config` → a ticket category shows a warning under its destination as soon
  as the picked category blocks Moddy (`destination_blockers()`), instead of
  waiting for a member's first click.
- The errors name the category and say "on the category"
  (`missing_bot_permissions_category`, `cannot_create_channel_category`); the
  old "(or server-wide)" hint is gone — following it could not work, and a
  Top.gg reviewer concluded Administrator was required. When a *core* permission is missing the user gets
`modules.tickets.errors.missing_bot_permissions`, naming exactly what is
missing, instead of a generic failure.

**Minimum (core flow)** -- `view_channel`, `send_messages`, `manage_channels`
(create / rename / move / delete channels), `manage_roles` ("Manage
Permissions": required to set any overwrite). `read_message_history` and the
rest come from `@everyone`/the bot's own overwrite when held.

**Optional** (feature degrades, never the ticket):

| Permission | Without it |
|---|---|
| `manage_messages` / `pin_messages` | the control message is not pinned; staff cannot be given message management in the channel |
| `create_private_threads` + `manage_threads` | the staff-thread button answers "cannot create thread" |
| `read_message_history` | no transcript capture / closure detection |
| `embed_links`, `attach_files` | nothing the bot sends needs them (Components V2) |
| `mention_everyone` | pings of non-mentionable roles do not ring |

**Closing answers before it deletes.** The deferred reply of an interaction
started in a ticket lives in that channel, so a follow-up sent after the
channel is deleted fails with `10008 Unknown Message`.
`close_ticket(..., before_delete=hook)` runs the confirmation / rating card
just before the channel goes (`close_then_answer` in `utils/ticket_views.py`).

| State | Who can see the channel |
|---|---|
| Open | `@everyone` denied · the bot · every role with `view` · the opener · everyone added by hand |
| **Claimed + `claim_lock`** | the same, but only the claimer, the `admin` roles, the opener and the manual participants may *write* |
| **Escalated** | the bot · only roles with `admin` · the opener · everyone added by hand (unless dropped, or kept read-only) |
| **Closed** | the bot · every role with `view` — the opener and the manual participants are hidden |

- **Escalation** keeps the opener (a ticket without them is meaningless) and the
  manually added people. The flow asks what to do with them — and asks only
  when there is somebody to ask about, so the confirmation never becomes noise:

  | Answer | What happens |
  |---|---|
  | **Keep them** | they read and write as before |
  | **Keep them, read-only** | `escalation_mute`: they follow along, they no longer weigh in |
  | **Remove them** | the manual participant list is emptied |

  Two answers were not enough: keeping someone in the room and keeping them
  *talking* are different decisions, and an escalation usually wants the first
  without the second.

  Escalating also **releases the claim and parks it** in
  `pre_escalation_claim`. An escalated ticket belongs to the responsibles, so
  the agent who had it must not keep the channel — and cancelling the
  escalation puts the same person back on it, rather than leaving the ticket
  unassigned. `set_escalated()` does both halves in one statement, so the two
  can never disagree.

  Escalation refuses outright when no role holds `admin`: escalating with
  nobody to escalate *to* would lock the ticket down to its opener and the
  server admins.
- **Closing deletes the channel, by default.** The ticket is locked, archived
  (if transcripts are on), the opener gets a DM (best effort — closed DMs are
  the norm, not an error), the log channel gets the permanent record, and the
  channel is then deleted for good. When transcripts are enabled, a spinner
  card (`build_archiving_message`) is posted in the channel *before* the
  archive capture runs, since that is the one step slow enough that a silent
  channel would read as broken; the channel disappears moments later
  regardless of how that card looked.
- **`keep_channel_on_close`** (module-wide setting, off by default) brings
  back the older behaviour instead: the channel survives, locked, behind a
  closing card (`TicketClosedView`) offering **Reopen** and **Delete the
  channel** (`admin` only). `close_message` then shows on that card, exactly
  as it always did — turning the setting off is what moves it to the closing
  DM instead (see `close_message` below).
- **Reopening restores the map exactly**, because it is rebuilt, not undone —
  and it DMs the opener too. The closure was announced in a DM; its
  cancellation has to be, or a member told their ticket was over never learns
  that a channel which vanished from their list is back. Only reachable when
  `keep_channel_on_close` is on.

---

## The ticket message

The pinned message a ticket opens with is **entirely** the category's
`open_message`: its title line, its body, its footer. The module adds no
heading and no meta line of its own, so an admin editing that field is editing
the whole of what their members read.

The default (`default_open_message()`) is what that looks like:

```
### <:ticket:…> Ticket #{number}
Thanks for opening a ticket. Describe your request as precisely as you can —
the team will answer you here.
-# Opened by · {user} · `{category}`
```

A line holding nothing but `---` becomes a real Components V2 **separator**
(`split_message_blocks` → `add_message_body`). It is the only piece of layout
an admin can ask for from a text box: markdown's horizontal rule does not exist
inside a container.

**The buttons live outside the container**, on the view itself. A container is
the card; the actions belong under it, not inside its frame. Every card in
`utils/ticket_views.py` follows the same shape — container first, then
`_add_rows(self, …)` — and `tests/test_tickets.py` asserts no `ActionRow` ends
up inside a `Container`.

Which buttons appear is `buttons` (see the schema). The **registered shell**
(`TicketControlView()`, built with no category) deliberately declares *every*
button id: a registered view matches on custom_id, so an id the shell never
declared would be a dead button after a restart, whatever that guild
configured.

| Button | Style | Icon |
|---|---|---|
| Close | red | `TICKET_CLOSE` (a padlock) |
| Claim | **blue**, straight after Close | `TICKET_CLAIM` |
| Escalate | grey | `TICKET_ESCALATE` |
| Staff thread | grey | `TICKET_STAFF_THREAD` |
| Participants | grey | `TICKET_PARTICIPANTS` |
| Request closure | grey, in the "…" menu by default | `TICKET_CLOSE_REQUEST` |

**The "…" menu** (`OverflowMenu`) holds the actions the category does not show as
buttons, with the same callbacks and checks; no hidden action, no menu. Claim is
in neither place when `claim_enabled` is off. Its ids are
`moddy:tickets:ctrlmenu:<action>` and the shell declares them too. Discord allows
five buttons per row: the rest, and the menu, go on a second row (with exactly five buttons, the last one goes down with the menu).
It is left out when the opening message has so many `---` blocks that the 40
components limit would be exceeded. A ticket already open keeps its old message.

### Who is in a ticket, and why

`presence_of(target, category, ticket)` (`modules/tickets.py`) is the only place
that answers it. Only what was added **by hand** is stored; the rest is read from
the category each time, which is what makes a move or an escalation right without
anything to update.

| Why | Stored | When the ticket is moved / escalated | Remove by hand |
|---|---|---|---|
| `owner` — opened it | `owner_id` | stays | no |
| `manual` — member or role added by hand | `participants`, `participant_roles` | stays (an escalation asks: keep, read-only, remove) | yes |
| `manual_role` — through a role added by hand | — | follows that role | remove the role |
| `dm` — added to a modmail by DM | `dm_participants` | stays, same question | yes |
| `category` — staff role of the category (`view`, or `admin` once escalated) | — | **follows the new category** | no, category setting |
| `admin` — server administrator | — | sees everything | no |

- `participant_info` keeps who added each of them, and when.
- **Adding somebody who is already there is an error that says why they are**;
  removing somebody whose access is not manual is one too.
- A move releases the claim when its holder is not staff of the new category.
- Every path (form, `/ticket add` / `remove`, action) goes through
  `TicketService.update_participants`, which judges each target on its own and
  puts the lists back when Discord refuses the permissions.
- The answer (`build_participants_card`) and the form
  (`TicketParticipantsModal`: add / remove, no "replace") both list people by
  reason (`participants_summary`).

---

## Pings

**A ping is its own message, and the bot deletes it immediately**
(`TicketService.ping`). Discord has already delivered the notification by the
time the message goes, so nothing is lost — and the ticket is not left with a
permanent wall of blue names at the top of every card. Three places ping:
opening a ticket, requesting a closure, escalating.

This also sidesteps the Components V2 rule that used to force the mentions
*into* the card: Discord rejects any message carrying both a `content` field
and the `IS_COMPONENTS_V2` flag that discord.py sets for every `LayoutView`, so
a ping could never have ridden along with a card anyway.
`tests/test_tickets.py::TestNoContentWithLayoutView` guards both halves — no
`send()` in the service passes `content=` and `view=` together, and `ping`
still deletes what it sent.

On a ticket opening, the ping covers the opener, the category's
`ping_role_ids`, and — unless `ping_staff_roles` is switched off — every role
that can actually *see* this category's tickets. Pinging a role that cannot
read the ticket would be pure noise, which is why it is the `view` holders and
not an arbitrary list.

---

## Automatic follow-up

For the tickets opened by somebody who then says nothing. Per category, off by
default: `/config` → the category → *Automatic follow-up*, or the dashboard.

1. **Opening**: only the member is pinged (a card asks them to describe the
   request). The staff are not.
2. **Silence** for `follow_up_delay` minutes, **or a message that says nothing**
   ("Hi!"): one occurrence. Moddy nudges the member and the timer restarts.
3. At the `follow_up_attempts`-th occurrence Moddy **closes** the ticket. The
   nudge before it says so and gives the date; hence a minimum of 2.
4. **A real answer**: the staff are pinged (`ping_role_ids`, plus the category's
   roles with `ping_staff_roles`) and the follow-up is over for this ticket.

**Starting with the claim** (`follow_up_on_claim`, *Start the timer* → *When the
ticket is claimed*). The ticket opens like any other: the staff are pinged, nothing
runs and nothing closes. When somebody claims it, Moddy reads the conversation: if
the member has not described the request yet, the wait starts there, the ticket is
🟡 while claimed, and the answer pings the claimer only. Releasing the ticket ends
the wait. Without the claim system (`claim_enabled: false`) the opening is used. A
ticket still waiting unclaimed when the setting changes is handed to the staff.

**No stale countdown**: when the wait ends, moves or is replaced by a new card, the
cards already sent lose their date (`_retire`, found again by their component id).

It covers the opening only: it does not start again when a member goes quiet
later (the closure detection and the **Nudge** button are for that). Claiming
(unless it starts there) or escalating ends it. A nudge by hand restarts the timer without counting. A
modmail is nudged in the member's DM; only the opener's messages count.

**What is an answer** (`core/tickets/follow_up.py`, pure):

- a file, a sticker or a forwarded message is one;
- a bare greeting is recognised from a word list, without any call;
- the rest is read by Claude Haiku on Bedrock (`ticket_follow_up`, 300 calls a
  day per server). Key missing, quota spent, outage, unreadable verdict: the
  message **counts as an answer**, so a failure pings the staff and never closes
  a ticket.

Messages sent in a burst are read together (20 s). The texts go to AWS Bedrock
and are left out of the gateway's staff logs (`metadata["private"]`).

**Shown** as 🟡 in front of the channel name and as its own group on the dashboard,
until the member answers (🔴, the staff are rung) or somebody claims or escalates.

**State**: `tickets.follow_up_since` (`NULL` = no follow-up) and
`follow_up_count`. `bot.ticket_follow_up` (`services/ticket_follow_up.py`) is swept
every minute by `cogs/tickets.py`; each step is a compare-and-set on
`follow_up_since`. The channel is read again before every nudge and closure, and
for every ticket on the first sweep after a start, so an answer sent while Moddy
was offline is found. A conversation that cannot be read is never closed.

---

## The staff thread

A **private** thread, so the opener never sees it. Discord has no role-based
membership for threads, so it is not pre-filled with every staff member: each
staffer joins by running the action once.

That leaves one hole, and `Tickets.on_thread_member_join` closes it:
**mentioning somebody inside a thread adds them to it.** One stray ping is
enough to hand a ticket's opener the staff-only conversation about them.
Anyone joining who is not allowed to see this category's tickets *as staff* is
therefore removed again, straight away.

The rule is `TicketService.may_be_in_staff_thread`: the member's **role** grant
decides (`view` on the category), never their presence in the ticket. The
opener and the manually added participants hold `view` through the ticket
itself — and the staff thread is precisely the room they must not be in.

---

## The `tickets` table

One row per ticket **channel** that exists in Discord. `channel_id` is UNIQUE
and is the only lookup key the runtime uses: a ticket action always happens
inside its own channel, so the channel id *is* the ticket's identity. That is
also why the ticket control buttons need no id in their `custom_id`.

```sql
CREATE TABLE tickets (
    id                   BIGSERIAL PRIMARY KEY,
    guild_id             BIGINT NOT NULL,
    channel_id           BIGINT NOT NULL UNIQUE,
    panel_id             TEXT NOT NULL,
    category_id          TEXT NOT NULL,
    number               INTEGER NOT NULL,      -- per-guild counter
    channel_guild_id     BIGINT,                -- where the channel is; NULL = guild_id
    owner_id             BIGINT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'open',   -- open | closed
    escalated            BOOLEAN NOT NULL DEFAULT FALSE,
    staff_thread_id      BIGINT,
    participants         BIGINT[] NOT NULL DEFAULT '{}',
    participant_roles    BIGINT[] NOT NULL DEFAULT '{}',
    dm_participants      BIGINT[] NOT NULL DEFAULT '{}',   -- modmail, by DM
    participant_info     JSONB NOT NULL DEFAULT '{}',      -- {"<id>": {"by", "at"}}
    close_requested_by   BIGINT,
    close_request_reason TEXT,
    close_request_to_staff BOOLEAN,     -- TRUE: member → staff, FALSE: staff → opener
    claimed_by           BIGINT,        -- who is handling it right now
    claimed_at           TIMESTAMPTZ,
    pre_escalation_claim BIGINT,        -- parked there while escalated
    escalation_mute      BOOLEAN NOT NULL DEFAULT FALSE,
    opened_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at            TIMESTAMPTZ,
    closed_by            BIGINT,
    close_reason         TEXT,
    CONSTRAINT tickets_guild_number UNIQUE (guild_id, number)
);
```

`number` is **predicted** by `next_ticket_number()` before the channel is
created, so the channel gets its final name in the same call that creates it —
renaming afterwards would spend one of the two renames Discord allows per
channel per 10 minutes, and a staffer's `/ticket rename` right after opening
would then hang. Two simultaneous opens can still collide on
`tickets_guild_number`; the insert falls back to a fresh `MAX(number) + 1` and
retries, leaving the channel name one off rather than attempting a rename that
may not go through for ten minutes. Cheaper and simpler than an advisory lock
for a rare race.

The four claim columns and `close_request_to_staff` are added by an
**idempotent migration** (`ALTER TABLE … ADD COLUMN IF NOT EXISTS`) next to the
`CREATE TABLE`, so a database created before the claim system — or before close
requests learned which way they point — gains them on the next boot with no
manual deploy step.

### Moddy staff tickets

One kind of row in this table comes from nowhere in the server's config: the
ticket the **Moddy team** opens with `t.ticket` (see
[LINKED_ROLES.md](LINKED_ROLES.md)). It carries the sentinel pair
`panel_id = category_id = "__moddy_staff__"`, and `TicketService.resolve()`
short-circuits on it: its panel and category are built on the spot from the
guild's Moddy Team role (`staff_ticket_context`) rather than read from
`guilds.data.modules.tickets`.

That is what makes it work in a server that never enabled the module — and what
stops an admin deleting a category mid-conversation from breaking one. The
category grants `admin` to the Moddy Team role and to nothing else, carries
`close` and `participants`, and has claiming off. Everything else — the verbs,
the buttons, the channel cleanup listener, the closing card — is the code above,
unchanged.

A ticket channel deleted by hand is forgotten by
`Tickets.on_guild_channel_delete`. Without it, the member's open-ticket quota
would count a channel that no longer exists and they could never open another.

---

## Actions

Every one of them is a method on `bot.tickets`
(`services/ticket_service.py`), a `/ticket` subcommand, **and** — for the ones
a category puts on the ticket message — a button. The buttons are the shortcut;
the commands are the contract. Both call the same method, so they cannot drift.

| Action | Permission | Notes |
|---|---|---|
| `open_ticket` | `can_open` | Enforces `max_open_per_user`. Name (with its status dot), overwrites and topic go in with the channel, in one call. |
| `close_ticket` | `close` | Locks, archives (if enabled), DMs the opener, logs, then deletes the channel — unless `keep_channel_on_close` is on, in which case it posts the closing card instead. |
| `reopen_ticket` | `close` | Only reachable when `keep_channel_on_close` kept the channel. Rebuilds the map and DMs the opener with a link back. |
| `delete_ticket` | `admin` | Only reachable from the closing card (`keep_channel_on_close`). Destroys the channel. |
| `request_close` | `view` | **Bidirectional** — see below. Returns `(ticket, to_staff)`. |
| `accept_close_request` | the side that was asked (`close`, or the opener on a staff offer) | Closes with the reason given for asking. |
| `cancel_close_request` | the side that was asked, or being the requester | Refusing, or withdrawing your own request. |
| `claim_ticket` | `claim` (`admin` while escalated) | Posts a claim notice in the channel. |
| `unclaim_ticket` | `claim` for your own, `unclaim_others` for someone else's | |
| `toggle_claim` | *see above* | What the button runs. |
| `escalate` | `admin` | Asks about manual participants when there are any; releases and parks the claim. |
| `deescalate` | `admin` | Restores the parked claim. |
| `move_ticket` | `move` **in the current category** | The destination's permissions replace the current ones — that is the point of moving. People added by hand stay; the claim is released if its holder is not staff there. The pinned message is redrawn with the new category's text and buttons (`refresh_control_message`), and a notice in the channel says who moved the ticket and where. Nobody is pinged. |
| `nudge_owner` | any role of the category (`view` through a role: the opener and the people added by hand do not count) | Pings the opener in the channel; by DM for a modmail. Once every 5 minutes per ticket (`NUDGE_COOLDOWN`, in memory). Refused when the opener left. |
| `rename_ticket` | `rename` | Keeps the status dot. |
| `add_participant` / `remove_participant` | `participants` | Members *or* whole roles. See *Who is in a ticket, and why*. |
| `open_staff_thread` | `staff_thread` | Private thread; each staffer joins by running the action once (Discord has no role-based thread membership). |
| `evict_from_staff_thread` | — | Housekeeping, run by the thread guard. |

### As `actions/` actions

Five of them are also declared once as actions (`services/ticket_actions.py`,
guide [ACTIONS.md](../guides/ACTIONS.md)), so every surface (slash, button, later
the dashboard and the shades) goes through the same runner. The service still decides everything (`can_open`, limits,
per-role permissions); a `TicketError` becomes a refusal carrying its own key.

| Action | Risk | Who calls it | Notes |
|---|---|---|---|
| `tickets.open` | `MEDIUM` | panel buttons / menu (`_open_from_panel`), a shade | Needs the module. `category` = `panel_id:category_id` or an exact name; without one, a single openable category is used, several → refusal `ticket_category_needed` with the list in `data`. |
| `tickets.close` | `HIGH`, `always_confirm` | `close_and_offer_rating` (`/ticket close`, the close button, the closure suggestion), a shade | `extras["before_delete"]` keeps the answer-before-deletion hook. A shade's request would be judged and always confirmed (refused until Shades brings the judge). |
| `tickets.add_participant` | `HIGH` | `/ticket add`, a shade | No Guard `targets` (hierarchy would refuse what `/ticket add` allows); a target found only in someone else's words is refused in the handler. `via`: `channel` (default) or `dm` (modmail). |
| `tickets.claim` | `MEDIUM` | `/ticket claim`, a shade | The button's toggle (`toggle_claim`) and `/ticket unclaim` are not migrated yet. |
| `tickets.nudge` | `MEDIUM` | the **Nudge** button, `/ticket nudge`, a shade | `nudge_owner`. |

**Configuration as actions**: `TicketsModule.CONFIG_SCHEMA =
TicketsConfig` (panels → categories, plus `settings`) and the module is in
`services/module_config_actions.py::CONFIGURABLE`, so the module has
`tickets.get_config` / `tickets.configure` / `tickets.set_state` (MEDIUM,
`manage_guild`; a shade's change is always confirmed by the requester). A patch merges panels by
id, the categories of a panel by id and `settings` field by field; ids and
`message_id` stay read-only, panel / category texts are `FREE_TEXT`. After the
save, `TicketsModule.after_config_change(previous)` deletes the messages of
panels that disappeared or were switched off and re-posts the others (what
`/config` does); the undo (`module_config.restore`) goes through the same hook.
`validate_config` still decides (plan limits, real text channel, real Discord
category).

No Discord permission is declared on them: the bot's are checked by the
service where Discord checks them (category overwrites), and ticket rights are
the module's own. `close` / `add_participant` / `claim` have `module=None`
because Moddy staff tickets exist without the module, exactly as `/ticket`
already allowed. Humans see exactly the same cards as before.

### A close request points both ways

Its buttons, like those of the modmail offer, are **Close the ticket** (red,
padlock) and **Continue the conversation** (grey, `TICKET_CONTINUE`). The closure suggestion
has **Mark as resolved** (green, check) instead of the first. The padlock always
means "close" in a ticket: never on the other answer.

`/ticket close-request` (and the optional `close_request` button) is **one
action with two directions**, decided by who runs it:

| Run by | Direction | Who is rung | Who answers the card |
|---|---|---|---|
| a member (`view`, no `close`) | asks the staff to close | the roles holding `close` | the staff |
| a staffer (`close`) | offers the closure to the opener | the opener | the opener — and the staff, who could have closed it outright |

Neither side is forced: the card carries **Close the ticket** and **Keep it
open**. Accepting goes through `accept_close_request`, which closes the ticket
with the reason the requester gave — the opener holds no `close` permission, so
that method does the checking itself and calls `close_ticket(...,
bypass_permission=True)`. Nothing else may set that flag.

The direction is **stored** (`close_request_to_staff`), not recomputed when the
buttons are clicked: a card is answered later, possibly after the requester's
roles changed or after they left the server, and who may answer depends on
which way the request pointed when it was made.

Failures are raised as `TicketError` carrying an **i18n key**, never a formatted
string: the caller decides whether to answer in the actor's language (a slash
command) or the ticket's (a message posted in the channel).

---

## Modmail (tickets by DM)

A modmail **is** a ticket: `tickets.source = 'modmail'`, same service, same
commands, same transcripts, ratings and stats. The member stays in their DM with
Moddy, the staff answer from the ticket channel. `services/modmail_service.py`
(`bot.modmail`) only owns what a ticket does not have: which server a DM is for,
and keeping both sides in step.

### Configuration

`modmail`, next to `panels`, one per server, **panel-shaped** (`id: "modmail"`,
`enabled`: `false` by default, `categories`: the ordinary category schema):

```jsonc
"modmail": {
  "id": "modmail", "enabled": true,
  "staff_guild_id": null,    // the server the staff answer from; null = this one
  "channel_id": null,        // optional: where the contact message is posted
  "message_id": null,        // owned by the bot
  "title": null, "description": null, "accent_color": 5793266,
  "categories": [ /* same as a panel's */ ]
}
```

It is not counted in the panel quota; its categories follow the per-panel limit.
`max_open_per_user` is ignored (see below). `/config` → Tickets lists it once it is configured; until
then it is a row of the Settings screen. The contact message (channel, wording, colour) is one form behind the screen's "…" menu.

### Staff on another server

`staff_guild_id` puts the ticket channels, the staff roles and the roles to ping on
another server that has Moddy. The configuration stays on the members' server.

| Belongs to the **staff** server | Stays on the **members'** server |
|---|---|
| `discord_category_id`, `permissions`, `ping_role_ids` | `allowed_role_ids`, `denied_role_ids`, contact message, wording |
| ticket channel, staff thread, `/ticket` commands, language of the staff cards | numbering, transcripts, ratings, stats, log channel, language of the DMs |

- `tickets.guild_id` is always the members' server; `channel_guild_id` is the
  other one, `NULL` when there is only one. **Never look a ticket's channel up in
  `guild_id`**: use `TicketService.ticket_channel()` and `home_guild()`.
- **Rights** (`TicketsModule.authorize_change`): choosing a server, or adding
  anything of the left column, takes *Manage Server* on **both**. Removing does not.
- **Changing server** resets the left column (`clear_staff_side`) and is refused
  while conversations are open, unless Moddy already left the previous server.
- **Moddy leaves the staff server**: the modmail closes to members
  (`modmail_active`) and `/config` says so.
- `/ticket` is published there through `ModuleBase.command_hosts()`.
- **Selectors.** Discord's native selects only list the current server, and a
  mention of something elsewhere shows nothing. `StaffSide` (`tickets_config.py`)
  tells each screen which case it is in: names in backticks and plain lists
  (`TicketRemoteSelect`, 25 per list, 4 lists: the 100 highest roles); nothing to
  pick without rights over there.
- **People.** Somebody who is only on the members' server can only be added by DM.
  The form asks for their exact username or id (`TicketService.find_member`), since
  the native list holds the staff server. Their roles never count (`is_elsewhere`).
- The member never learns the name of the staff server.
- Limits: `/ticket add` and `/ticket stats <member>` pick on the server they are run
  on; reading the archives takes rights on the members' server.

### Opening

- **By writing to Moddy.** Any DM gets a server picker, then a category picker,
  when at least one shared server has an active modmail the member may use.
  Otherwise Moddy stays silent. One picker per five minutes; the servers are
  cached ten minutes (membership costs REST requests) and capped at 25.
- **From the contact message** (optional): its button sends the picker by DM, and
  explains how to allow DMs when they are closed.
- What the member wrote before choosing is passed on. Reading back **stops at the
  first other message from Moddy**, so an old picker can never hand one server
  what was written to another.
- The picker calls the `tickets.open_modmail` action (humans only).
- **One open modmail per member, across every server.** No unique index: an import
  may bring several, and the member then picks which one they are talking in (a
  native reply to a message of one of them also decides).

### The relay

| | Member → channel | Staff → DM |
|---|---|---|
| Form | webhook with the member's name and avatar; without `manage_webhooks`, the same signature as in a DM | plain text `<icon> [@**username**](<https://discord.com/users/<id>>): …` (`staff_prefix`); no link when the name needs a `\`, which Discord shows inside a link |
| Native reply | a quoted line linking to the message (a webhook cannot reply) | a real reply |
| Edit | applied | applied; edited into `//…`: withdrawn |
| Deletion | copy removed, a trace without the words stays | removed from the DM |
| Files | copied up to 25 MB (server limit), else a link | copied up to 10 MB, else a link |

- A **check mark** reaction confirms a message went through, removed after a few
  seconds. A message that did not gets a warning under it.
- **Never relayed**: a message starting with `//` (internal note), the staff
  thread, staff commands, bots and webhooks. A note edited into a normal message
  is not sent after the fact.
- `modmail_messages` links the copies (ids only, deleted with the ticket).
- Mentions never ring; role mentions become `@name` in the DM.

### Several people in one conversation

The staff choose where somebody joins, in the form or with two buttons after
`/ticket add` (`AddParticipantVia`, persistent):

- **In the channel**: they read everything, internal notes included, and what they
  write is sent to the member. Roles can only be added this way.
- **By DM** (`dm_participants`, 10 at most): they get the conversation in their own
  DMs and answer there; they see neither the channel nor the notes. Refused for a
  bot, a role, somebody who is not on the server or whose DMs are closed (the
  invitation has to arrive for the add to count).

What one of them writes goes to the channel under their name and to the other DMs;
staff messages go to all. `modmail_messages.user_id` says whose DM holds a copy
(`NULL` on old rows: the opener), so replies, edits and deletions follow in each
one. They join from the next message on: nothing older is sent. The others are
told who comes and goes, the invitation has a *Leave* button, and closing or
answering a closure offer stays the opener's. Somebody removed gets no later edit
and can no longer change what they sent. An escalation in read-only stops their
messages, not their copies. Following somebody else's conversation does not count
against the one-modmail limit; with both, Moddy asks which one a message is for.

### What differs from a channel ticket

- The opener is never in the channel, whatever its state. The pinned card says
  who is writing and how notes work.
- Claim, escalation, category change, nudge, closure offer, closure and reopening are
  sent to the member's DM through `bot.notifications`. The messages of the
  conversation are not (NOTIFICATIONS.md).
- The member may close from their DM at any time, without permission.
- Reopening is refused while the member has another open modmail; the staff are
  not told with which server.
- Adding somebody asks **where** (below).
- `/ticket move` only offers modmail categories, and a panel ticket cannot be
  moved into one.
- Transcript: `messages` holds what the member saw, `internal` the rest
  (docs/integration/TICKETS_INTEGRATION.md).

---

## Membership changes

Two listeners in `cogs/tickets.py`, neither of them a setting: both are facts
the staff and the member need, not features to opt into.

**When the author leaves** (`on_member_remove`), every ticket *they opened* and
that is still open gets a card saying so, with a **Close the ticket** button.
Only the tickets they opened: a ticket does not lose its purpose because
somebody who had been added to it left.

**With the automatic follow-up on the category**, the departure also starts a
countdown (`owner_left_at`): the ticket closes after `follow_up_delay` ×
`follow_up_attempts`, the time a silent ticket gets, whether the member had
described their request or not. The card gives the date and a **Keep open** button
(any staff of the category). Claiming or escalating stops it too, and a ticket
already claimed or escalated gets none. Coming back cancels it, and the nudges
start again if the member was still awaited; the presence is checked again before
closing. Modmails have none: they go on by DM.

Otherwise nothing closes by itself, and the button is not a shortcut past the permission
model — it calls `close_ticket` like everything else, so only somebody holding
`close` can act on it. A departure often *is* the end of a ticket, but not
always: a report still has to be acted on, a refund still has to be recorded.
The decision stays with the staff.

**When they come back** (`on_member_join`), `restore_member_access` puts them
back into every open ticket they belong to — the ones they opened *and* the ones
they were added to. Leaving a server drops the per-member channel overwrites
with it, so without this they would return to a ticket they opened and can no
longer read. Access is rebuilt from the stored ticket through
`sync_permissions` rather than patched, so a claim lock or an escalation that
happened while they were away is honoured exactly as it would be for anyone
else.

---

## Module settings

Three features and a log channel, stored in
`guilds.data.modules.tickets.settings` and edited from
**`/config` → Tickets → Settings**:

| Key | Default | What it does |
|---|---|---|
| `transcripts_enabled` | `true` | Archive the conversation when a ticket closes |
| `closure_detection_enabled` | **`false`** | Offer the closure when the conversation looks over |
| `rating_enabled` | `true` | Ask the opener to rate how they were looked after |
| `transcript_retention_days` | `0` | Days before a transcript is purged; `0` = forever, capped at 3650 |
| `log_channel_id` | `null` | Where the closing card is posted |

These are **module-wide, not per-category**, and that is the distinction worth
keeping: `claim_enabled` or `claim_lock` genuinely differ from one workflow to
the next, but a server archives its tickets or it does not. It also means one
place to switch a feature off, which is what "optional" has to mean.

Closure detection is the one that defaults to off: it spends AI quota, and
everything that goes through `bot.gateway.ai` is opt-in here.

A config written before these existed loads with the defaults above
(`normalize_settings`), so no guild has to be touched. The five keys are also
accepted flat at the root of the module config, for a dashboard write that
predates the `settings` object.

Each switch is its own row with an on/off button; the retention window opens a
one-field form behind the *Retention* button (a typo is refused, it never becomes "forever"); the log channel
is a `ChannelSelect`, which displays its own state — see CLAUDE.md rule 9.

---

## Transcripts

When a ticket closes, its conversation is exported, compressed and stored. The
member gets a link in their closing DM, the staff get the same link on the
ticket log card, and the dashboard renders the archive.

The exporter is **native** (`services/ticket_transcript_service.py`): it reads
`channel.history()` and writes a compact JSON body. No external exporter binary,
no extra language runtime, no subprocess, and no bot token leaving the process.
Railway bills almost entirely on resident memory ([RAILWAY.md](../infra/RAILWAY.md)), and
a second runtime kept alive to archive a few hundred tickets a day would be the
most expensive line on the invoice.

### What keeps it small

1. Short keys, and **every empty field omitted** — a plain text message costs
   about forty bytes before compression.
2. Authors stored **once**, in `ticket_transcript_authors`; a message carries
   only an author id.
3. The whole body compressed with zstd level 19 (`utils/compression.py`), which
   removes another 90%+ on conversational JSON.

Attachments are referenced by their CDN url, never downloaded: an archiver that
copies files is a storage bill, not an archive.

In practice a 30-message support ticket stores in roughly 300 bytes.

### The Components V2 trap

Moddy posts its own cards with Components V2, so their `content` and `embeds`
are **empty** and all their text lives in the component tree.
`extract_component_text` walks it. Without that, every card Moddy wrote — the
opening message, the closing card, every claim notice — would archive blank.

### Bounds

- **20 000 messages** per transcript. Beyond that the *most recent* are kept and
  `truncated` is set: losing the beginning of a very long ticket costs less than
  losing how it ended, which is what anyone reading an archive is looking for.
- **4000 characters** per message, like every other stored free-text field.
- **120 s** hard timeout on the whole export.

### It never fails a closure

`capture()` returns `None` on every failure path — a forbidden history, a
timeout, a database error — and logs it. The closure carries on and simply
offers no transcript link, rather than a dead one. Archiving is not worth
failing a closure over.

### Retention

`transcript_retention_days` is enforced by a daily task in `cogs/tickets.py`,
driven by the guilds that actually own transcripts rather than by every guild
Moddy is in. Deleting a transcript cascades to its authors.

> The exact schema, the body format field by field, the decompression
> algorithm and the `/transcripts/<key>` authorisation model are in
> [TICKETS_INTEGRATION.md](../integration/TICKETS_INTEGRATION.md) — that is what the backend
> implements against.

---

## Closure detection

When someone writes "merci, c'est bon" the ticket is almost always over, and
nobody closes it. `services/ticket_closure_detector.py` spots that and **offers**
the closure.

### The cost model comes first

This runs on every message of every ticket of every server, so the order of the
checks is the design:

1. `TicketService.is_open_ticket_channel` — an in-memory set of open ticket
   channel ids, hydrated once at boot. Answers "is this even a ticket?" without
   a query.
2. `looks_like_closure` — a purely structural prefilter, free and no I/O:
   8–160 characters, no `?` (a question is not a goodbye), no mention (still
   addressed to somebody), not a command, ticket older than 120 s with at
   least 3 human messages. There is no keyword gate: automod already embeds
   every message of every server it watches, so this narrower, opt-in
   feature doesn't save anything by gating itself behind a keyword list —
   and a list only ever catches the closing lines it anticipated.
3. A **20 s debounce** per channel, so "merci" two seconds before "attends en
   fait non" produces nothing.
4. Only then is the message embedded and scored.

The embedding engine, its cosine maths and its LRU+TTL cache are reused from
`core/automod/` rather than rewritten; only the reference corpus
(`services/data/ticket_closure_references.json`, 40 phrases across the five
languages) and the threshold are this module's own. The threshold is **0.62**,
deliberately higher than automod's 0.45: a false positive there routes a message
to a second model, a false positive here puts a card in front of everybody in
the channel.

### Suggesting is not granting

The card has one action button, and its callback re-derives the **clicker's**
permissions — never the permissions of whoever wrote the detected message:

| The clicker holds | What happens |
|---|---|
| `close` | `close_ticket()` |
| `view` only (typically the opener) | `request_close()` — the same close request `/ticket close-request` produces |
| neither | an ephemeral refusal |

Both branches go through the service, which is the only thing in the codebase
that checks a ticket permission. Offering a closure therefore cannot hand out
one. `tests/test_ticket_transcripts.py::TestClosureSuggestionAuthorisation`
pins this down.

The second button, **Not yet**, holds the suggestion off for six hours from that
click. One suggestion per ticket per window; everything the detector remembers
between messages is in memory, and losing a debounce timer to a redeploy costs
one slightly-early card — not worth a table.

---

## Ratings

The member who opened a ticket can say how they were looked after: one adjective
out of five, optionally who helped them, optionally a comment.

Scores are **adjectives, never numbers** — `Pas top`, `Moyen`, `Correct`,
`Très bien`, `Excellent`, translated in the five languages. "3/5" means nothing
consistent across people; "Correct" does.

### The modal

`TicketRatingModal` (`utils/ticket_rating_views.py`) uses three of Discord's
five top-level slots: a `RadioGroup` of the five adjectives, a `Select` of the
staff who actually touched this ticket, and an optional comment.

The staff picker is built from `claimed_by`, `closed_by` and the staff among the
participants, pre-selected on **the claimer, else the closer**, plus a *nobody
in particular* option — a real answer, not an empty one. It is a plain `Select`
rather than a `UserSelect` because a `UserSelect` cannot be pre-filled and
because nobody should be able to rate a member of the server who never touched
their ticket. With no candidate at all the component is dropped, and the modal
has two.

> `RadioGroup` exposes `.value`, not `.values`. Reading `.values` there silently
> returns nothing — see [MODALS_V2.md](../guides/MODALS_V2.md).

### The three moments

Discord requires `send_modal` to be the **first** response to an interaction, so
a single click cannot both close a ticket and open a form. The modal therefore
always opens on a second interaction: the first two paths close the ticket and
answer with an ephemeral card carrying a **Leave a review** button.

| Trigger | Where |
|---|---|
| `close_request` | the member accepts a closure the staff offered them |
| `self_close` | the member closes their own ticket, from the button or `/ticket close` |
| `dm_button` | the closing DM, days later |

The DM button is the durable one, and the interesting one. By the time it is
clicked the channel — and its `tickets` row — may be long gone, so it is a
`DynamicItem` carrying the **transcript key** and resolves everything from
`ticket_transcripts`: the guild, the opener (which is also the authorisation
check), the claimer, the closer. That is the same reason transcripts have no
foreign key on `tickets`.

Once left, the rating is shown in the DM (edited in place, button gone) and on
the ticket log card (edited through the `log_channel_id` / `log_message_id`
remembered on the transcript row).

One rating per **closure**, enforced by `UNIQUE (transcript_id)` rather than by
a check-then-insert: two clicks a few milliseconds apart would both pass a
check. Opening a fresh ticket for the same conversation is a new transcript
and can be rated again.

### `/ticket stats [staff] [days]`

Without `staff`: the team, ordered **by volume, not by average** — a single 5/5
must not outrank somebody who handled fifty tickets — with a caveat marker under
three reviews.

With `staff`: their volume, their average, the 1→5 histogram, and their ten
latest reviews with comments.

Read with plain SQL aggregates, not through `bot.stats`: that is built for
bounded counters and deliberately refuses to carry a user id as a dimension.
Ratings are named data about named people and live in their own table.

Volume is counted from `ticket_transcripts`, not from `tickets`: a closed ticket
whose channel was tidied away still counts towards the work its staff did.

Access is `Manage Server`, **or** the new per-category `stats` permission — in
which case the results are limited to the categories where the caller holds it.

---

## The ticket log

`log_channel_id` (module settings) is where Moddy posts one card per closure:
number, category, opener, claimer, closer, reason, duration, participant count,
the transcript link, and the rating as soon as there is one.

It is configured on the module rather than through `core/serverlogs/` on purpose:
that registry catalogues the 168 **Discord** events, and a ticket closing is an
application event of Moddy's own making. The calque is AltGuard's
`log_channel_id`, not the server-logs module.

`refresh_ticket_log` re-renders a posted card when a rating lands afterwards,
which is what `log_channel_id` / `log_message_id` on the transcript row are for.
It is best effort throughout: a card that cannot be edited — deleted message,
revoked permission, channel gone — must never turn a member's rating into an
error.

---

## Slash commands, published per guild

`/ticket` exists **only in the guilds where the module is enabled**. The
mechanism is generic, not ticket-specific:

1. The group is declared at **module level** in `cogs/tickets.py`, never as a
   Cog attribute — a Cog attribute would be added to the global tree by
   discord.py, which is exactly what must not happen.
2. `setup()` calls `bot.register_module_commands("tickets", [ticket_group])`.
3. `ModdyBot._register_guild_command_set()` adds it to a guild's tree only when
   `get_enabled_module_ids(guild_id)` contains the module.
4. `ModuleManager` calls `bot.resync_module_commands(guild_id)` after **every**
   config save, delete or dashboard-pushed reload. The bot skips the sync when
   the enabled set did not change — guild command syncs are rate-limited, and a
   save that only changes a colour must not spend one.

**If `/ticket` never appears**, the module and the cog are loaded by two
different mechanisms — `modules/tickets.py` by `ModuleManager.discover_modules()`,
`cogs/tickets.py` by `load_extensions()` — so tickets can work perfectly in
`/config` while the commands never publish. The startup log says which is the
case:

```
Module commands registered for 'tickets': ['ticket']      # setup() ran
Module-gated commands available: tickets -> ['ticket']    # on_ready
Guild commands synced for <name> (<id>) — modules: ['tickets']
```

A missing first line means the cog failed to load — look for
`[FAIL] Cog error tickets` earlier in the log. `modules: []` on the third means
no panel is enabled in that guild yet.

To give another module its own commands, do the same three things: declare the
group at module level, register it in `setup()`, and make sure the module's
`enabled` reflects what "this server uses the feature" means.

---

## Persistence

See [PERSISTENT_VIEWS.md](../guides/PERSISTENT_VIEWS.md). Three different models here, for
three different reasons:

| Surface | Model | Why |
|---|---|---|
| Ticket message, closing card, close request, escalation notice, escalation confirmation | **Registered views, static custom_ids** | The channel the click comes from *is* the ticket. An id in the custom_id would only add a second source of truth that could disagree with the channel. The ticket message's shell declares every button id, since which ones a guild shows is configurable. |
| Claim notice, archiving card, closing DM | **Nothing to register** | No interactive child at all. |
| The participants editor | **A Modal** | Deliberately excluded from persistence, like every modal: it is answered in the moment and Discord closes it on a restart anyway. |
| The public panel's buttons / dropdown | **`DynamicItem`** (`TicketOpenButton`, `TicketOpenSelect`), registered by `TicketsPersistence` | They carry the panel and category ids. |
| `/config` panel, category and permission screens | **`DynamicItem`**, registered by `TicketsConfigPersistence`; the wrapper views are deliberately *not* registered | They are scoped to an entity (a panel, a category, a role) that a static custom_id cannot carry — same as `LogsCategoryView`. |

**Settings inside, buttons outside.** Every `/config` screen has the same
shape. The container says what is set, in words (staff roles, who may open,
options…) and holds the selects that show their own value. What changes the rest
sits under the container, one button per subject and named after it
(Permissions, Who can open, Appearance, Messages, Options): never a column of
identical "Edit" buttons. Lists (panels, categories, roles) are text plus one
dropdown that opens the entry. A panel or category that cannot work yet says
what is missing under its name. Only the on/off switches of the settings screen
have a button inside, because that button is the state.

Creating a category asks everything it needs to work in a single form (name,
emoji, destination, staff roles with `DEFAULT_ROLE_PERMISSIONS`). Picking a role
on the permissions screen opens its rights (`RolePermissionsModal`, one checkbox
per permission).

**The "…" menus** hold the occasional actions: Edit (modmail), Rename, Repost,
Pause / Resume and Delete for a panel (`TicketPanelMenuAction`,
`moddy:tickets:pnlmenu:<action>:<panel>`); Pause / Resume and Delete for a
category (`TicketCategoryMenuAction`,
`moddy:tickets:catmenu:<action>:<panel>:<category>`). A menu action builds the
matching `TicketPanelButton` / `TicketCategoryButton` and runs its callback, so
the Manage Server check and the logic are the button's.

**Deleting** (a panel, a category, the tickets by DM) asks in a private answer of
its own (`TicketDeletionView`), the `/config` screen stays behind. `ask_deletion`
keeps the click in memory: its token brings that screen up to date once confirmed.
After a restart the deletion still works, the screen behind just stays as it was.
Deleting the tickets by DM takes the contact message down and resets
`config.modmail`, so the entry leaves the list. Tickets still open in a deleted
category can no longer be managed (`resolve` refuses: `category_gone`), hence the
"close the open tickets first" line.

Lists give each entry its own text block (`add_entries`), the last ones sharing one
past 15: a message holds 40 components.

The `/config` **root** (`TicketsConfigView`) is a normal registered view:
`interaction.guild_id` plus a Manage Server check is the whole auth context it
needs.

Because a `DynamicItem` reconstructs from scratch on every click, there is no
`self` to stage edits on — which is why the panel, category and permission
screens **apply every change immediately** instead of batching behind a Save
button. Deleting a panel or a category is the one exception: it asks first, on
the same screen.

Authorization is never carried by a view. Every callback resolves the ticket
from the channel, the category from the guild's config and the actor's
permissions from their roles. A stale button clicked a month after a restart is
therefore exactly as safe as a fresh one.

### A card never carries a mention

Discord rejects any message that carries both a `content` field and the
`IS_COMPONENTS_V2` flag, and discord.py sets that flag automatically for every
`LayoutView`. So `channel.send(content=..., view=SomeLayoutView())` is a
guaranteed `400 … The 'content' field cannot be used when using
MessageFlags.IS_COMPONENTS_V2` — and if the call is wrapped in a
`try/except HTTPException` that only logs, the message just silently never
appears.

Pings are therefore their own message, deleted immediately — see
[Pings](#pings). `tests/test_tickets.py::TestNoContentWithLayoutView` scans the
service for a `send()` that passes both, so this cannot come back.

---

## i18n

Two independent languages, and mixing them up is the easy mistake:

- **The actor's language** (`i18n.get_user_locale(interaction)`) for anything
  ephemeral — errors, confirmations, the `/config` screens.
- **The server language** (`TicketService.ticket_locale()`, which reads
  `utils/guild_language.py`) for anything posted *in* the ticket — the control
  bar, the closing card, the escalation notice, the staff thread, the DM. A
  ticket speaks one language, whoever is typing, and it is the same language
  as the rest of Moddy on this server (`/config` → **Server settings**).
  Categories used to carry one each; they no longer do.

Keys live under `modules.tickets.*` in the five locale files.
`tests/test_tickets.py` asserts the five stay in step, key for key.

Command names and descriptions are localized separately, in all 32 Discord
locales — see [COMMAND_LOCALIZATION.md](../guides/COMMAND_LOCALIZATION.md).

---

## Backend / dashboard contract

The dashboard writes `guilds.data.modules.tickets` directly and notifies the bot
on Redis with `module_id: "tickets"` (see
[MODULE_SYSTEM.md §3bis](../guides/MODULE_SYSTEM.md)). `TicketsModule.on_external_config_change`
then does what `/config` does on save:

- **updated** → re-post every enabled panel, take down the paused ones. Reloading
  the config alone is not enough: a panel is a *message*, and its title, its
  buttons and its very existence are stored state that only a re-post brings in
  line.
- **deleted** → take every panel message down and write nothing back (the config
  is already gone; writing would half-resurrect the module).

The transcripts, the ratings and the module settings have their own contract —
the exact schema of the three tables, the compressed body format field by field,
the decompression algorithm, the `/transcripts/<key>` authorisation model and
the aggregate queries the dashboard needs:
**[TICKETS_INTEGRATION.md](../integration/TICKETS_INTEGRATION.md)**.

The short version: the bot is the only writer of `ticket_transcripts`,
`ticket_transcript_authors` and `ticket_ratings`; the dashboard reads them and
writes only `settings`. And `staff_thread` inside a transcript body is staff-only
content that must be withheld from the ticket's own author.

The recap relayed to `moddy:dashboard` reports `panels`, `panels_posted` and
`panels_failed`, so an admin can tell a save that stored fine but could not post.

`message_id` is **owned by the bot**. The backend always keeps the stored one and
ignores what the dashboard sends: the bot re-posts on every save, so an open page
holds an outdated id. A panel removed, switched off or moved from the dashboard
loses its message through `on_config_replaced(previous)`, which
`ModuleManager.reload_module` calls with the config the live instance held (not
available when the save lands right after a restart).

Enabling or disabling the module also adds or removes `/ticket` in that guild —
handled automatically, no extra event needed.

---

## Extending the module

- **A new ticket action**: add the method to `TicketService` (raising
  `TicketError` with an i18n key), then a `/ticket` subcommand. Only add a
  button if it belongs in the five most-used — the control bar is one row.
- **A new permission**: add the constant, put it in `TICKET_PERMISSIONS`, add
  `modules.tickets.permissions.<key>.{name,description}` to the five locale
  files. `admin` expands to the whole tuple, so it needs nothing else. The
  permissions form and the audit line pick it up on their own (a form's
  checkbox group holds 10 options: an eleventh permission needs a second one).
- **A new per-category setting**: add it to `normalize_category()` with a safe
  default (every stored config predates it), then to the right modal —
  appearance, access, messages or options. A yes/no setting goes into the options
  modal's `CheckboxGroup` (`_CATEGORY_SWITCHES`) rather than becoming a
  component of its own: a modal is capped at five top-level components.
- **A new ticket-message button**: add the constant, put it in
  `TICKET_BUTTONS` (order matters — that tuple *is* the row order), add
  `modules.tickets.actions.<key>` and `modules.tickets.buttons.<key>_hint` to
  the five locale files, then a spec line in `TicketControlView._build_view`.
  The `/config` picker and the registered shell pick it up on their own.
- **A new panel style**: add it to `PANEL_STYLES`, teach `build_panel_view()`
  to render it and `max_categories_for_style()` its ceiling.
