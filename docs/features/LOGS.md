# Advanced Server Logs

> Records **166 events across 18 categories** into the server's own log
> channels — who did what, to whom, and what changed.
>
> Read this before touching `core/serverlogs/`, `modules/logs.py`,
> `modules/configs/logs_config.py` or `cogs/logs.py`.

| | |
|---|---|
| Module id | `logs` |
| Module (config + routing) | [modules/logs.py](../../modules/logs.py) |
| Config UI | [modules/configs/logs_config.py](../../modules/configs/logs_config.py) |
| Discord wiring | [cogs/logs.py](../../cogs/logs.py) |
| Event catalogue | [core/serverlogs/registry.py](../../core/serverlogs/registry.py) |
| Rendering | [core/serverlogs/renderer.py](../../core/serverlogs/renderer.py) |
| Delivery | [core/serverlogs/dispatcher.py](../../core/serverlogs/dispatcher.py) |
| Forum posts | [core/serverlogs/forum.py](../../core/serverlogs/forum.py), [db/repositories/log_forum_posts.py](../../db/repositories/log_forum_posts.py) |
| Audit correlation | [core/serverlogs/audit.py](../../core/serverlogs/audit.py) |
| Listener API | [core/serverlogs/service.py](../../core/serverlogs/service.py) |
| Builders | [core/serverlogs/listeners/](../../core/serverlogs/listeners/) |
| Tests | [tests/test_logs.py](../../tests/test_logs.py), [tests/test_logs_forum.py](../../tests/test_logs_forum.py), [tests/test_logs_i18n.py](../../tests/test_logs_i18n.py) |

---

## What a server sees

One embed per event, in the channel the category is bound to:

```
┌──────────────────────────────────────────────┐
│ <:addrole:…> Role(s) added to a user         │  heading     = icon + i18n title
│ > **User:** @dyvion_ (<@120…>)               │  lines       = "> **Label:** value"
│ > **Added:** <@&966…>                        │
│ > **Reason:** Join Roles                     │
│                                     [avatar] │  thumbnail   = the subject
│ Moddy#0001                       26/07 13:12 │  footer      = executor + timestamp
└──────────────────────────────────────────────┘
```

The heading is a `### ` line **inside the description**, not `embed.title`:
Discord renders custom emojis in an embed description and prints them as raw
text in a title. An entry that carries a jump link (`entry.url()`) turns its
heading into a markdown link instead of using `embed.url`.

The accent colour states the nature of the event at a glance:

| Kind | Colour | Meaning |
|---|---|---|
| `create` | green `0x57F287` | something appeared |
| `delete` | red `0xED4245` | something disappeared |
| `update` | blurple `0x5865F2` | something changed |
| `moderation` | orange `0xF28500` | a moderator acted |

The kind is **inferred** from the event name (`*_create` → create, `*_delete`
→ delete, everything else → update), with a small override table in
`registry._KIND_OVERRIDES` for the names that would infer wrong (`ban_add`
is moderation, not a creation).

> **Components V2 exception.** These messages use a classic
> `discord.Embed`, not `ui.Container`. Logs are posted through a channel
> **webhook**, and Discord rejects the `IS_COMPONENTS_V2` flag on a webhook
> message that carries a classic embed. This is the same documented
> exception `modules/starboard.py` relies on, and it is the only place in
> the logs system where CLAUDE.md rule 1 does not apply. Everything else —
> the `/config` panel and its modals — is Components V2 as usual.

---

## Architecture

```
Discord gateway ──▶ cogs/logs.py ──▶ core/serverlogs/listeners/<category>.py
                     (wiring only)      (builds the entry)
                          │                    │
                          │                    ▼
                          │            core/serverlogs/service.py
                          │             open() → is it logged?  ─── modules/logs.py
                          │             submit() → where to?         (config + routing)
                          ▼                    │
              core/serverlogs/audit.py              ▼
              ("who did this")        core/serverlogs/renderer.py  →  core/serverlogs/dispatcher.py
                                        (the one renderer)        (webhook, batching)
```

Each layer has exactly one job:

* **`cogs/logs.py`** — `@commands.Cog.listener()` methods, nothing else. It
  never decides what a log says. Adding a field to a log never touches it.
* **`core/serverlogs/listeners/<category>.py`** — one builder per event: what
  lines the log carries. `channels.py` is the reference for style.
* **`core/serverlogs/registry.py`** — the catalogue. Categories, events, colour
  kinds, i18n key names. Everything else reads it instead of hardcoding.
* **`modules/logs.py`** — the stored configuration and the routing
  (`channels_for(event)`).
* **`core/serverlogs/renderer.py`** — the **only** place that decides what a log
  looks like, plus the value formatters every listener must use.
* **`core/serverlogs/dispatcher.py`** — webhooks, batching, back-pressure.
* **`core/serverlogs/audit.py`** — a short-lived audit-log cache so a gateway
  event can be attributed to a moderator without a single REST call.

### The listener contract

```python
entry = await service.open(member.guild, "user_join", subject=member)
if entry is None:                     # not logged, muted channel, ignored actor
    return
entry.line("account_created", fmt_time(member.created_at))
entry.line("member_count", fmt_number(member.guild.member_count))
await service.submit(member.guild, entry)
```

`open()` returns `None` immediately when the server does not log the event.
On a server that logs nothing, every listener costs one dict lookup — that
is what makes 166 events affordable.

**Every value goes through a formatter** (`fmt_user`, `fmt_channel`,
`fmt_role`, `fmt_time`, `fmt_duration`, `fmt_bool`, `fmt_number`,
`fmt_permissions`, `escape`). Never build a user-facing value with a bare
f-string: markdown in a nickname or a channel topic would otherwise break
the layout of every log around it.

---

## Icons

Every category and every event has an icon, and all of them come from one
place: **`utils/emojis.py::LOG_EMOJIS`**, the server-logs icon set (158
icons, listed in [docs/guides/EMOJIS.md](../guides/EMOJIS.md)). Resolve one by name with
`log_emoji("createchannel")` — an unknown name returns `""` rather than
raising, so a typo can never stop a log from being delivered.

Category and event icons are the **only** thing that draws from that set. Four
kinds of icon stay on the bot's own general set (`utils/emojis.py`, the plain
constants) because they are generic `/config` chrome, not something specific
to logs — the same reasoning that keeps the module icon on `NOTE` instead of a
log icon:

- the module icon in the `/config` module picker (`LogsModule.MODULE_EMOJI`);
- going back a screen (root panel, the category screen, the options screen) —
  `BACK`;
- opening Options (`SETTINGS`) (clearing the whole configuration is the shared
  Manage panel's "Delete configuration");
- the three real on/off settings — ignore bots, attach transcripts, merge
  duplicates — which use `TOGGLE_ON` / `TOGGLE_OFF`, **the only toggle icon
  pair anywhere in the bot** (every other `/config` panel with a switch uses
  the same two constants; there is no second pair).

Pagination inside the category checklist uses the bot's usual page arrows
(`BACK` / `NEXT`), never `left` / `right` from the logs set. The two arrows have no text and sit
right under the checklist, inside the container; each is disabled at its end of
the list, and the page number is in the section title. "Enable all" / "Disable all" on the
same checklist tick or untick every event: they are actions, not switches, so
they use the bot's check and cross (`DONE` / `UNDONE`). Both are grey buttons, and the one that
would change nothing is disabled: "Enable all" when every event of the category
is on, "Disable all" when none is.

`tests/test_logs.py::test_the_config_panel_draws_only_from_the_logs_icon_set`
pins exactly which constant goes where, and
`test_every_toggle_in_the_bot_uses_the_one_toggle_icon_pair` guards the bot-wide
rule: no file outside `utils/emojis.py` may reference the retired toggle icon
ids.

A category has **two** icons of its own, and they are not interchangeable:

| Field | Where it shows | What it has to say |
|---|---|---|
| `LogCategorySpec.emoji` | the `/config` panel — picker, list, category screen | *which category this is* |
| `LogCategorySpec.log_icon` | a log message whose event has no icon of its own | *what happened* |

They are never the same icon for any category — a test asserts it.

An event's icon is resolved in two steps (`registry.event_emoji`):

1. its own entry in `registry._EVENT_ICONS`, keyed by the **bare** event name
   so the same act keeps the same icon in every category that declares it (a
   ban looks like a ban in `server` and in `moderation`);
2. failing that, its category's `log_icon`.

All 166 events of the catalogue are listed in `_EVENT_ICONS`; the fallback is
there for a future event, not as the normal case (a test asserts both).

**Prefer the official log icons.** The set's `create*` / `update*` / `remove*`
/ `*created` / `*updated` / `*deleted` family is what a log is supposed to look
like: a channel topic change is a *channel update*, so it gets
`updatechannel`, not a decorative speech bubble. A more specific icon is kept
only where the set has one for that exact thing **and** it says more than the
generic verb — `permissions`, `locked`, `timedout`, `ban`, `kick`, `pickcolor`,
`roleicon`.


## Categories

| Id | Name (en-US) | Events |
|---|---|---|
| `server` | Server | 38 |
| `messages` | Messages | 5 |
| `users` | Users | 7 |
| `moderation` | Moderation | 17 |
| `channels` | Channels | 21 |
| `roles` | Roles | 8 |
| `threads` | Threads | 9 |
| `voice` | Voice | 6 |
| `invites` | Invites | 3 |
| `automod` | Discord AutoMod | 9 |
| `emojis` | Emojis | 4 |
| `stickers` | Stickers | 5 |
| `soundboard` | Soundboard | 5 |
| `events` | Events | 12 |
| `stage` | Stage | 4 |
| `polls` | Polls | 5 |
| `webhooks` | Webhooks | 5 |
| `applications` | Applications | 3 |

A **category is the unit a channel is bound to** — you cannot send two
events of the same category to two different channels. That is deliberate:
166 individual routes would be unusable in a config panel.

The same real-world occurrence can live in **two** categories: a ban is both
`server.ban_add` and `moderation.ban_add`. They are two distinct keys with
two distinct destinations, so a server can send bans to `#server-logs`, to
`#mod-logs`, or to both. Listeners emit the **bare** event name (`ban_add`)
and `LogsModule.channels_for()` fans it out to every category that declares
it and has not excluded it.

---

## Configuration (`/config` → Logs)

Three screens, **no save button** — every change applies immediately:

| Screen | What it does |
|---|---|
| **Root** | One entry per configured category (channel + `N/N events logged`), always visible (a plain hint when nothing is configured), a picker to open one, a "send everything to one channel" shortcut, and the shared **Manage** button (state + delete configuration) |
| **Category** | The channels this category posts to (up to `MAX_CHANNELS_PER_CATEGORY = 3`) and a paginated checklist of its events (25 per page) |
| **Options** | Ignored channels, ignored roles, ignore bots, attach transcripts, merge duplicates, log language |

Applying on the spot is not a style choice: the category screen is built
from `DynamicItem`s (they carry the category and the page in their
`custom_id`), and a dynamic item is rebuilt from scratch on *every* click —
there is no `self` on which to stage pending edits. See
[docs/guides/PERSISTENT_VIEWS.md](../guides/PERSISTENT_VIEWS.md).

### Stored schema — `guilds.data.modules.logs`

```jsonc
{
  "categories": {
    "server":   { "channel_ids": ["123456789012345678"], "disabled_events": ["user_kick"] },
    "messages": { "channel_ids": ["456789012345678901"], "disabled_events": [] }
  },
  "ignored_channel_ids": ["789012345678901234"],
  "ignored_role_ids": [],
  "ignore_bots": false,
  "attach_transcripts": true,
  "merge_duplicates": true
}
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `categories` | object | `{}` | Only categories the admin actually configured. Unknown category ids are dropped on load. |
| `categories.<id>.channel_ids` | array of snowflake **strings** | `[]` | Destinations, max **3**: text / announcement channels, threads, or **forums** (one post per category, see *Forum destinations*). Extra entries are truncated. A category with no channel logs nothing. |
| `categories.<id>.disabled_events` | array of bare event names | `[]` | **Exclusions only.** Anything not listed is enabled. Names unknown to the registry are dropped. |
| `ignored_channel_ids` | array of snowflake strings | `[]` | Max **25**. Matches the channel, its parent category, and a thread's parent. |
| `ignored_role_ids` | array of snowflake strings | `[]` | Max **25**. A member holding one of these roles is never the subject of a log. |
| `ignore_bots` | bool | `false` | Skip events whose subject/actor is a bot. |
| `attach_transcripts` | bool | `true` | Attach `.txt` transcripts and overflow files. When `false`, files are dropped and only the embed is sent. |
| `merge_duplicates` | bool | `true` | Deliver one log per **act** instead of one per registry event — see *Merging duplicates* below. |

The **language of the log messages** is not stored here: it is the server
language, set once in `/config` → **Server settings**
(`guilds.data.settings.language`, see `utils/guild_language.py`). A `locale`
key left over from an older config is ignored on load.

Two conventions matter here:

* **Snowflakes are strings** in stored JSON (project-wide convention).
  `modules/logs.py::_int_list()` accepts both and coerces to `int`, so an
  integer written by an older client still loads.
* **Only exclusions are persisted.** An event added to the registry later
  therefore starts **enabled** on every server that already had its category
  bound — which is what an admin expects from "log this category".

The module has **no separate on/off switch**: `enabled` is computed as "at
least one category has a channel". Removing the last channel disables the
module.

### Backend / dashboard contract

The dashboard writes `guilds.data.modules.logs` directly and notifies the
bot over Redis (see
[docs/integration/BACKEND-INTEGRATION.md](../integration/BACKEND-INTEGRATION.md) and
[docs/guides/MODULE_SYSTEM.md](../guides/MODULE_SYSTEM.md)). Three things to know:

1. **`on_external_config_change()` is deliberately not implemented.** That
   hook exists for modules whose configuration is *visible* in Discord — a
   panel message to re-post, channel overwrites to re-apply, an external
   service to notify (`modules/altguard.py` is the example). The logs module
   posts no panel and holds no Discord-side state: reloading the config is
   the whole of the change. This is a decision, **not an oversight** — if
   the logs module ever grows something visible (a "logging started" notice,
   a pinned summary), the hook has to be added at the same time.
2. **Validation is not run on the dashboard's behalf.**
   `LogsModule.validate_config()` (every bound channel exists and the bot
   can `view_channel` + `send_messages` + `embed_links` there, plus
   `send_messages_in_threads` when it is a forum; a media channel is refused) is what
   `/config` enforces. A dashboard write that skips it stores a channel the
   bot cannot post in; delivery then fails silently per channel and only
   logs a warning bot-side. The dashboard should mirror the same
   permission checks before saving.
3. **Changing a channel leaves the old webhook behind.** Moddy creates a
   webhook named `Moddy Logs` in each destination channel on first delivery
   (see below). If a channel is unbound — from `/config` or from the
   dashboard — that webhook is **not** deleted: it simply stops being used.
   It is inert (Moddy holds no reference to it after a restart, and it is
   never reused for another channel), but it stays visible in the channel's
   integration settings until someone removes it. Deleting it automatically
   was rejected: the bot cannot tell its own leftover webhook from one an
   admin has since repurposed, and deleting a webhook is not reversible.

---

## Merging duplicates

Discord and Moddy describe the same act in several ways, **on purpose**. A
mute applied through Moddy produces three true, useful events:

| Event | Source | What it knows |
|---|---|---|
| `moderation.mute_add` | `services/case_service.py` | the case reference, the moderator, the reason as typed |
| `users.user_timed_out` | gateway `on_member_update` + audit log | the expiry date, the reason Discord recorded |
| `moderation.mute_add` (mirror) | the same gateway event, mirrored into the moderation category | the expiry date |

A server that sends `moderation` and `users` to the **same** channel gets
three near-identical embeds for one click. `merge_duplicates` (on by
default, toggled in the Options screen) collapses them into one:

* `registry.merge_family(event)` declares which events describe one act, and
  how much context each carries. Families today: mute, unmute, ban, unban,
  kick, warn, unwarn, and role changes (the combined `user_roles_update`
  against the focused `user_roles_add` / `user_roles_remove`).
* The service holds a family member for `MERGE_WINDOW = 3 s` — the siblings
  come from different sources and arrive within milliseconds of each other,
  but in no guaranteed order — then delivers the **richest** one
  (`LogEntry.absorb`), enriched with every labelled line the others had and
  it did not. A label already present is never repeated, so a merged mute
  shows one **Reason**, not two. The absorbed events are named under the log
  (`Merged with: A user was timed out`), so nothing is silently swallowed.
* **Merging is per channel.** A sibling routed to a channel the winner does
  not reach is still delivered there, on its own. A server that already
  splits `moderation` and `users` across two channels therefore loses
  nothing by leaving the option on — there was no duplicate to merge.

Two consequences worth knowing:

* Events in a family are delivered ~3 s late. For a kick that is up to ~5 s,
  since `on_member_remove` already waits up to 2 s for the audit entry that
  tells a kick from a plain leave.
* **Only declared families are ever held back.** Merging on a generic
  "same event, same subject" rule would collapse two messages deleted in a
  row from the same author into one log — losing a log is worse than showing
  two, so ordinary events are dispatched immediately and untouched.


## Delivery

Logs fire hardest exactly when a server is in trouble — a raid, a mass ban,
a purge. Posting them with `channel.send` would burn the bot's own
rate-limit buckets and slow every other command down, so:

* every log goes out through a **channel webhook** named `Moddy Logs`,
  created on demand (requires `manage_webhooks`), with its own rate-limit
  bucket;
* up to **10 embeds per request**, batched over a **0.75 s** window, so a
  burst of 200 deletions collapses into a handful of calls;
* **one worker task and one bounded queue per destination channel**
  (`QUEUE_MAXSIZE = 500`). When the queue is full the **oldest** pending
  entry is dropped and counted — a flood degrades into "the most recent
  events", never into unbounded memory. A warning is logged every 100 drops.
* an idle worker exits after 30 s and is restarted by the next `enqueue`.

**Fallbacks.** `manage_webhooks` is checked **in the log channel** (Discord
checks it there) and is **optional**: the module declares no guild-level
permission (`REQUIRED_BOT_PERMISSIONS = []`, `SENDS_MESSAGES = False`), only
`view_channel` + `send_messages` + `embed_links` per log channel. No
`manage_webhooks`, webhook creation refused or the 15-webhook limit (30007)
→ delivery falls back to a plain `channel.send`, after checking
`send_messages` / `embed_links` there (the transcript file is dropped without
`attach_files`; an obfuscated channel is skipped). "No webhook" is cached for
5 minutes only (`NEGATIVE_WEBHOOK_TTL`), so a newly granted permission is
picked up. A webhook deleted behind Moddy's back (10015) is recreated and the
batch retried once; a 400 on a multi-embed batch is resent embed by embed.
Only non-5xx / non-429 errors invalidate the cached webhook. Without
`view_audit_log`, `executor()` returns at once: logs are written without
"who", with no audit wait.

### Forum destinations

A category bound to a **forum** writes in a post of its own, so a server can
keep every log in one forum, or only some categories, mixed with text channels.
Nothing extra is stored in the config: a forum id in `channel_ids` is enough
(MDY-156 imports work as they are).

* `LogsModule.destinations_for(event)` returns a `ForumPost(forum_id, category)`
  for a forum and the plain channel id otherwise. A ban sent to the same forum
  by `server` and `moderation` lands in both posts, and duplicates merge per post.
* **Created as soon as the forum is chosen**: `LogsModule.open_forum_posts()` opens,
  in the background, the post of every category bound to a forum. "Send everything
  to one channel" therefore creates them all. Called by the `/config` destination
  selects, a dashboard change and a resumed module; existing posts are kept. If
  Discord refuses one, the rest of that forum is left to its first logs.
* **Named** after the category in the server language. A later language change does not rename it. No emoji in the name:
  Discord does not draw custom emojis there and Unicode ones are not used.
  When the forum makes a tag mandatory, the tag named like the category is used,
  else the first non-moderated one.
* **Its first message is plain text** (`opening_message`), the one place where a
  container would be worse: the forum list shows the text of that message, and
  only "Click to see message" for an embed.
* **Reused** through `log_forum_posts`, across restarts. An archived post
  reopens when a log is written in it. Archived **and** locked needs Manage
  Threads: without it a new post replaces it.
* **Deleted**: the next log creates a new post and is delivered in it.
* An outage while looking a known post up drops the batch rather than creating
  a duplicate. A refused creation (permission, thread limit) is retried after
  5 minutes (`RETRY_AFTER`).
* The creation, archiving and reopening of these posts are **not logged**
  (`is_log_post`): they would reopen the "Threads" post forever. Renaming,
  locking and deleting them are.
* Permissions, checked by `/config` in the forum: `send_messages` ("Create
  Posts"), `send_messages_in_threads`, `embed_links`, `view_channel`.
  `manage_webhooks` stays optional; one webhook serves every post of the forum.

**Threads** have no webhook of their own: the parent channel's webhook is
used with `thread=`.

**Entries carrying files** (transcripts, overflowing message bodies) are
sent on their own — attachments are per-message and cannot be batched.

### Size limits

Individual values are capped in the renderer (`MAX_DESCRIPTION = 4000`,
`MAX_FIELD_VALUE = 1000`), and a block longer than a field allows is moved
to a `.txt` attachment rather than silently cut. On top of that,
`LogEntry._fit()` enforces `MAX_EMBED_TOTAL = 5800` on the **whole** embed:
Discord rejects an over-budget message entirely, so a log with many fields
(a permission diff over a dozen roles) would otherwise never arrive.
Trailing fields are dropped first, the description is shortened only if that
is not enough, and the reader is always told the log was shortened
(`modules.logs.values.size_limit`).

---

## Audit-log correlation — "who did this"

The gateway says *that* a role was deleted; only the audit log says *who*
deleted it. A naive `guild.audit_logs(limit=1)` is unreliable (the audit
entry and the gateway event race, either can arrive first) and expensive
during a raid.

So `cogs/logs.py` feeds every `on_audit_log_entry_create` into
`core/serverlogs/audit.py` — free, it comes over the gateway — and a listener
that needs an executor calls:

```python
executor, reason = await service.executor(
    guild, discord.AuditLogAction.channel_delete, channel.id)
```

which looks the cache up, then waits **up to 2 s** for a matching entry to
arrive, then gives up. **No REST call is ever made.** Cached entries live
`CACHE_TTL = 20 s`, 60 per guild.

A log whose executor could not be resolved is still sent, without a footer:
"we know it happened" beats "we said nothing".

---

## Adding an event

Three steps, nothing else:

1. **Registry** — add the bare event name to its category in
   `_CATALOGUE` (`core/serverlogs/registry.py`). Add a `_KIND_OVERRIDES` entry
   only if the name would infer the wrong colour.
2. **i18n** — add two keys **in all five locales**
   (`fr`, `en-US`, `es-ES`, `pt-BR`, `de`):
   * `modules.logs.events.<category>.<event>` — the short name in `/config`
   * `modules.logs.titles.<category>.<event>` — the embed title
3. **Builder** — emit it from a listener in `core/serverlogs/listeners/`, and
   wire the gateway event in `cogs/logs.py` if it is a new one.

Optionally, give it its own icon in `registry._EVENT_ICONS` (a name from
`LOG_EMOJIS`); without one it inherits its category's.

The `/config` panel paginates itself, the stored config validates the new
key away on old servers, and the event starts **enabled** everywhere its
category is bound.

`tests/test_logs_i18n.py` reads the listener sources: a new
`entry.line("something")` or `modules.logs.values.<key>` fails the suite
until it is translated in all five locales. That is the point — a missing
key does not crash, it renders as `[modules.logs.…]` in a production log
channel.

## Changing what a log says

* **Wording** — edit `locales/<locale>.json` under `modules.logs`. No Python.
* **A field of one log** — edit that one builder in
  `core/serverlogs/listeners/`.
* **The look of every log** — `core/serverlogs/renderer.py`, and only there.

---

## Known gaps and deliberate choices

### `moderation` events with no source yet

Wired today: `warn_add/remove`, `mute_add/remove`, `ban_add/remove` (via
`services/case_service.py::_log_to_server` → `core/serverlogs/listeners/moderation.py`),
`kick_add` (Discord audit log), `auto_moderation` (Discord AutoMod).

These are declared in the registry, served by
`core/serverlogs/listeners/moderation.py::log_case_event(...)`, and **nothing
calls them**:

| Event | Why |
|---|---|
| `case_delete`, `mass_case_delete` | Moddy cannot delete a case — there is no `delete_case` in `db/repositories/moderation.py` |
| `case_update` | Only reached today by the `restrict` / `revoke_access` sanctions; a reason edit or a manual status change is not mirrored yet |
| `kick_remove` | A kick cannot be "lifted" |
| `report_create`, `reports_ignore`, `reports_accept` | Moddy has no report system |
| `user_note_add`, `user_note_remove` | Notes are recorded as case events, and the case service does not mirror them |

They are declared on purpose so they light up the day the feature lands,
without touching the logs system. The natural hook-ups are
`db.add_event` (notes), `db.update_case_reason` and `db.set_status_manual`
(`case_update`) — but from **`CaseService`**, not from the DB repository:
`_log_to_server` is where the guild-scope check and the "a log never breaks
the moderation action" guarantee live.

### Members not in the cache

Guilds are not chunked at startup, so most members are unknown to discord.py.

* **Departures** (`user_leave`, `user_kick`, `kick_add`) listen to
  `on_raw_member_remove`, which fires for everyone. `on_member_remove` only
  fires for cached members: never use it here. For an uncached member the join
  date and the roles are unknown and left out, and `ignored_role_ids` cannot
  be applied.
* **Changes** (`user_timed_out`, `mute_add`, role, nickname and avatar changes) still come
  from `on_member_update` / `on_user_update`, which need the previous state:
  the first change of an uncached member is not logged. Known limit.

### Deleted or edited messages no longer in cache — the message vault

discord.py keeps 1000 messages for every server together, so most deletions
arrive on `on_raw_message_delete` without the message. When the **message
vault** is configured ([MESSAGE_VAULT.md](MESSAGE_VAULT.md)), the raw paths ask
it for the content:

| Listener | With the vault | Without it |
|---|---|---|
| `on_raw_message_delete` | author, creation time, text, attachment names, stickers, reply + note `recovered_from_vault` | "content unknown" note (`uncached_message`) |
| `on_raw_bulk_message_delete` | up to 100 messages recovered into a `.txt` transcript + note `recovered_partial` | `uncached_messages` note |
| `on_raw_message_edit` (new, `cogs/logs.py`) | before (latest revision older than the edit) / after | not logged (as before) |

The vault captures only servers that log `message_delete`, `message_edit` or
`message_bulk_delete`, and honours the module's ignored channels and actors at
capture **and** at read time. The cached paths are unchanged.

### `channel_voice_status_update`

Discord ships no gateway event for a voice-channel status change and
discord.py has no enum member for it, so it is matched on the **raw audit
action id `192`** (`cogs/logs.py::_VOICE_STATUS_ACTION`). This has not been
confirmed against a live server: if the id is wrong or Discord removes the
action, the event is simply never emitted — harmless, but the config panel
would advertise a log that never fires.

### Not validated live

The system is covered by 70 unit tests but **has never run against a real
Discord server**. Worth checking on a test guild before it reaches
production: webhook creation and reuse, the `manage_webhooks` fallback,
batching under a burst of deletions, the 1–2 s audit-correlation windows
(they may need widening), the raw action id above, and the rendering of at
least one event per category.

### Premium

Logs are **not** premium-gated today — every server gets all 18 categories.
If that changes, `utils/subscription.py::is_guild_premium` is the check (see
[docs/guides/PREMIUM.md](../guides/PREMIUM.md)); the natural knobs are the number of
categories a free server may bind and `MAX_CHANNELS_PER_CATEGORY`.

`MERGE_WINDOW = 3 s`, `MAX_CHANNELS_PER_CATEGORY = 3` and `MAX_IGNORED_CHANNELS` /
`MAX_IGNORED_ROLES = 25` (the Discord select limit) are working values, not
researched ones.

---

## Tests

```bash
python3 -m pytest tests/test_logs.py tests/test_logs_i18n.py -q
python3 -m pytest tests/test_persistent_views.py -q
```

* `tests/test_logs.py` — registry consistency, routing and fan-out, stored
  schema round-trip, ignore lists, rendering (escaping, truncation,
  attachments, size budget), duplicate merging (one channel, split channels,
  option off), the icon set (every event resolves to one, generic UI chrome
  stays on the bot's normal icons), delivery and batching.
* `tests/test_logs_forum.py` — forum posts: creation, reuse, archive, lock,
  deletion, outages, routing, permissions, panel.
* `tests/test_logs_i18n.py` — every event name, title, field label, standalone
  value and Discord permission name exists in all five locales, and no stale
  translation is left behind after a rename.

## Mass actions

While a mass action runs, its role changes and unbans are not logged one by one
(`LogService.mute_bulk`, 60 s, renewed by the action). One entry per event is written at the
end by `log_mass_action` (`core/serverlogs/listeners/members.py`), in the usual events:
`user_roles_update`, `user_roles_add` / `user_roles_remove`, `ban_remove`.
See [MASS_ACTIONS.md](MASS_ACTIONS.md).
