# Shades ↔ backend / dashboard contract

What the backend and the dashboard may read or write for **Shades** (Moddy as a
conversational character — [docs/features/shades/](../features/shades/README.md)).
Created in P1-02; every later session that adds a key, a table or a Redis key
for the outside world extends this file.

> Part 1 status: the module exists only on test servers. The dashboard should
> not offer Shades anywhere else (see *Switches*).

---

## 1. Switches (bot environment)

| Variable | Default | Effect |
|---|---|---|
| `SHADES_ENABLED` | `false` | Global kill switch. False = Shades exists nowhere. |
| `SHADES_GUILD_IDS` | empty | Comma-separated test server ids. The module exists only there. |

Both are bot-side (Railway) and read at startup. A server outside the list, or
any server while `SHADES_ENABLED` is false:

- does not see the module in `/config`;
- has its stored config **ignored** (never loaded);
- gets `{"ok": false, "error": "unavailable"}` back from a pushed config
  (`module_updated` / `update_panel`, see `ModuleManager.reload_module`).

The dashboard has no way to read these variables today: keep its own list of
test servers in sync, or hide Shades entirely until part 1 is validated.

Shades never runs on a mini-bot.

---

## 2. Module config — `guilds.data.modules.shades`

Written by `/config` (bot) and may be written by the dashboard, then pushed to
the bot like any module config (`docs/guides/MODULE_SYSTEM.md` § 3 bis).

```jsonc
{
  "state": "paused",                 // paused | simulation | active
  "shade_id": "moddy",               // part 1: always "moddy"
  "channels": {
    "ignored": [],                   // channel ids (ints); max 25
    "blind": [],                     // channel ids; max 25
    "confidential": []               // channel ids; max 25
  },
  "commanders": { "mode": "perms", "roles": [] },  // mode: perms | roles; roles: max 25 ids
  "block_permission": "moderate_members",          // a discord.Permissions flag name
  "voice": "on_demand",              // on_demand | off (used from P2-21)
  "confirmation": {                  // P2-01: when the requester confirms first
    "mode": "critical",              // never | critical | selected | always
    "actions": []                    // action ids, for mode "selected"; max 50
  },
  "judge_threshold": "HIGH",         // P2-01: MEDIUM | HIGH (HIGH and CRITICAL are always judged)
  "delegation": {                    // P2-01: approval requests
    "enabled": true,
    "actions": "all",                // "all" or a list of action ids; max 50
    "approvers": "perms"             // "perms" (whoever has the rights) or role ids; max 25
  },
  "pins": {                          // P2-04: pins on its own (PLAN §6.4 bis)
    "on_own": true,                  // false = only when someone asks
    "max_per_channel_day": 3         // 1..10, per channel and per UTC day
  },
  "memory": {                        // P2-06: structured memory (PLAN §9, §12)
    "guild": true,                   // server notes written / used
    "channel": true,                 // channel notes written / used
    "export_cap": "same_shade"       // origin_guild | same_shade | all_shades: the widest
  },                                 //   scope a member note born here may have elsewhere
  "initiative": {                    // P2-10: the shade speaks on its own (PLAN §4.2)
    "enabled": false,                // OFF by default
    "intensity": "discrete",         // off | discrete | normal | chatty
    "channels": [],                  // channel ids (strings); max 25; [] = every channel it
                                     //   reads, except confidential ones and the staff channel
    "revive": false,                 // "revive a dead channel" (listed channels only)
    "quiet_hours": null              // or {"start": "23:00", "end": "08:00", "tz": "Europe/Paris"}
  },                                 //   initiatives only; may span midnight; tz = IANA, default UTC
  "staff_channel": null,             // P2-10: the shade's staff channel id (string), or null
  "ask_role": null,                  // P2-10: role mentioned for urgent matters only, or null
  "app": "…"                         // ownership key, absent = Moddy (never a mini-bot here)
}
```

Rules (validated by `shades/config.py::ShadesConfig`):

- **Unknown keys are kept**, at every level (including inside `channels` and
  `commanders`). The dashboard may store part 2 keys early; the bot keeps them
  on every save and does not interpret them.
- Ids may be sent as numbers **or digit strings** (JavaScript-safe); the bot
  stores ints, deduplicated.
- `state`: absent or unknown is read as **`paused`** for this module (unlike
  the generic rule, where absent = active). A first save from `/config` stores
  `"paused"` explicitly; the state is then changed from *Manage* only.
- An invalid stored config is not loaded: the shade stays silent in that
  server until it is fixed.
- Error codes (i18n `modules.shades.errors.<code>`): `invalid_shape`,
  `invalid_state`, `invalid_shade`, `invalid_channel_id`, `too_many_channels`,
  `invalid_role_id`, `too_many_roles`, `invalid_commanders_mode`,
  `invalid_permission`, `invalid_voice`, `channel_not_found`, `role_not_found`,
  and since P2-01 `invalid_confirmation_mode`, `invalid_action_id`,
  `too_many_actions`, `invalid_judge_threshold`, `invalid_delegation`, and
  since P2-04 `invalid_pins`, and since P2-06 `invalid_memory`, and since
  P2-10 `invalid_initiative`, `invalid_quiet_hours`, `invalid_timezone`
  (the P2-10 keys are validated by `shades/initiative.py::parse`; the stored
  `staff_channel` / initiative channels must exist, `ask_role` must exist
  and is never `@everyone`). An invalid P2-10 value read at runtime means
  initiatives **off** and no staff channel.
- `confirmation`, `judge_threshold` and `delegation` only affect what a
  **shade** does; a moderator's own slash command is never confirmed.
  `/config` → Shades exposes `confirmation.mode`, `judge_threshold` and
  `delegation.enabled`; the action lists and approver roles are dashboard-only
  for now.

Channel lists:

| List | Meaning |
|---|---|
| `ignored` | The shade perceives nothing there and never answers there. |
| `blind` | As `ignored`, **and** never a source of anything: context, search, memory, summaries. |
| `confidential` | The shade may talk there; nothing said there leaves the channel. |

A thread follows its parent channel. `blind` differs from `ignored` since
P2-06: no memory note is ever written from a blind channel, and a note from
another server whose origin channel became blind (or confidential) is not
used any more.

`commanders.mode = "roles"` is stored but its exact meaning is an open
question (PLAN §19, question 3); nothing reads it in P1-02. Since P2-11 the
trigger actions read it: Manage Server **and** one of `commanders.roles`
(the owner always may).

### `triggers` / `triggers_on_own` (P2-11, PLAN §4.1)

Not declared in `ShadesConfig` (read through `model_extra`, RAM budget);
validated by `shades/triggers.py::parse_stored` when present (error
`invalid_triggers`). `triggers_on_own` (bool, default `false`): the shade may
add a canned reply on its own. `triggers` is a list (≤ 10 `wake` + ≤ 15
`reply`, words unique once folded) of:

```jsonc
{
  "word": "quoi",              // ≤ 32 chars, letters/digits/space/'/- only, folded match, whole words
  "kind": "reply",             // wake | reply
  "position": "end",           // anywhere | end | start | whole (only punctuation / emojis around)
  "replies": ["feur"],         // reply only: 1-5 texts ≤ 100 chars, moderated once when saved
  "chance": 15,                // 0-100, default 100 wake / 20 reply (lowered by the frequency test)
  "cooldown_channel_s": 600,   // default 0 wake / 600 reply
  "cooldown_member_s": 3600,   // default 0 wake / 3600 reply
  "reply_to_message": true,
  "note": "running gag",       // optional, ≤ 300, moderated; data for the shade
  "note_author": "123",        // member id, or "shade"
  "added_by": "123"            // member id, or "shade"
}
```

Writers: the actions `triggers.*` / `wake_words.*` (through the shade, with
validation, frequency test, moderation, undo) and `/config` → Shades →
*Triggers* (remove one, switch `triggers_on_own`). A dashboard writing this
key must keep the same bounds; it should not write a reply text that did
not go through moderation.

### `wakeups` (P2-12, PLAN §4.2 bis)

`{"enabled": true, "max_pending": 20}` (defaults; `max_pending` 0-50). Not
declared in `ShadesConfig` (read through `model_extra`); validated by
`shades/wakeups.py::validate_settings` when present (error
`invalid_wakeups`). `enabled: false` refuses new wake-ups and pauses the due
ones (`paused_reason = "shade_off"`).

**Table `shade_wakeups`** (bot writes; the dashboard may list them and set
`status` to `paused` / `cancelled`, or back to `active` after recomputing
`next_fire_at`): see `docs/infra/DATABASE.md`. `next_fire_at` is UTC, always
recomputed from the local rule; `created_by = 0` means the shade set it on
its own (counts as an initiative). **`recurrence`** (null for a one-shot):

```jsonc
{
  "freq": "weekly",          // daily | weekly | monthly | yearly
  "interval": 1,             // 1-52, every N periods counted from "start"
  "days": ["fri"],           // weekly only: mon..sun
  "month_day": 12,           // monthly / yearly: 1-31 (31 → last day; 29 Feb → 28 Feb)
  "month": 3,                // yearly: 1-12
  "time": "18:00",           // local HH:MM in the row's timezone (DST gap → next existing minute)
  "start": "2026-12-11",     // local date the rule started (interval anchor)
  "until": null,             // last local date (inclusive) or null
  "count": null              // number of fires or null
}
```

A subset of RFC 5545 RRULE (`FREQ`, `INTERVAL`, `BYDAY`, `BYMONTHDAY`,
`BYMONTH`, `UNTIL`, `COUNT`, time from `DTSTART`).

### `events` (P2-13, PLAN §4.2 ter)

`{"enabled": true, "on_own": false, "max_subscriptions": 20}` (defaults;
`max_subscriptions` 0-50). Not declared in `ShadesConfig` (read through
`model_extra`); validated by `shades/events.py::validate_settings` when present
(error `invalid_events`). `enabled: false` refuses new subscriptions and pauses
the ones that fire (`paused_reason = "shade_off"`); `on_own` lets the shade
subscribe itself to **public** events (cooldown ≥ 1 h, counts as an initiative).

**Table `shade_event_subscriptions`** (bot writes; the dashboard may list them
and set `status` to `paused` / `cancelled` / `active`): see
`docs/infra/DATABASE.md`. `event` is a key of the server-logs registry and must
be on the whitelist (`shades/events.py::WHITELIST`): public
`server.user_join` (a filter is required), `users.user_boost`,
`threads.thread_create`, `polls.poll_finalize`; staff `server.ban_add`,
`server.ban_remove`, `server.user_kick`, `users.user_roles_add`,
`users.user_timed_out`, `moderation.warn_add` (staff = only the configured
`staff_channel`). `filters`:
`{"channel_ids": [..≤10], "role_ids": [..≤10], "bots": "any|no|only"}`, only the
filters the event allows. **A dashboard write must tell the bot**: the bot keeps
an in-memory index (no SQL per event) refreshed only when the bot itself changes
a row; a change made elsewhere is seen at the next restart (a Redis
invalidation message is a follow-up).

Redis (all expiring): `shades:evt:seen:{sub}:{subject|channel}` (15 s, same
occurrence once), `shades:evt:agg:{sub}` (list) + `shades:evt:agg:{sub}:n`
(count, grouping window 60 s), `shades:evt:cd:{sub}` (cooldown),
`shades:evt:hour:{guild}:{event}:{hour}` (≤ 6 wake-ups per event per hour).

### `server_emojis`, `gifs`, `jokes` (P2-14, PLAN §10.1, §10.2, §11)

- `server_emojis`: `{"favorites": ["<emoji id>", ...], "excluded": [...]}` (≤ 25
  each, ids as text). Favourites are offered first to the shade; excluded
  ones are never used (messages or reactions).
- `gifs`: `{"frequency": "never" | "rare" | "sometimes", "banks": ["moddy", "guild"]}`
  (defaults `rare`, both). `rare` = one GIF per channel per 3 h, 3 per server
  per day; `sometimes` = 1 h, 10 per day.
- `jokes`: `{"allow_dark": false, "allow_adult": false}`. `allow_adult` only
  ever applies in NSFW channels (checked by the code).

Not declared in `ShadesConfig` (read through `model_extra`), validated by
`shades/expression.py::validate` when present (errors `invalid_server_emojis`,
`invalid_gifs`, `invalid_jokes`).

**Table `shade_gifs`** (GIF banks, see `docs/infra/DATABASE.md`). The dashboard
may list a server's rows (`bank = 'guild' AND guild_id = …`) and delete them.
**It must not insert rows as `approved`**: a server GIF is inserted `pending`
and becomes usable only after SafeSearch (`services/shades_gifs.py::moderate`,
or the `/config` add flow which does both). Links: https on an allowed host
(`SHADES_GIF_HOSTS`, default Tenor / Giphy / Imgur); Discord CDN links are
refused (they expire). Tags: the English vocabulary of `shades/gifs.py::TAGS`.
The Moddy bank (`bank = 'moddy'`, `guild_id` NULL) is filled by the team.

Redis (all expiring): `shades:emo:{guild}` (ZSET emoji id → uses, ≤ 50, 30 days),
`shades:gif:recent:{guild}` (last 10 GIF ids, 7 days), `shades:gif:cd:{channel}`,
`shades:gif:day:{guild}:{day}`, `shades:jokes:pool:{source}:{lang}:{cats}` (24 h),
`shades:jokes:told:{guild}` (ZSET, 60 days), `shades:jokes:ok:{lang}:{source:id}`
(moderation verdict, 30 days), `shades:jokes:adapt:{lang}:{source:id}` (LLM
adaptation, 90 days, shared by every server).

---

### `member_quotas` (P2-17, PLAN §5.4)

```jsonc
"member_quotas": {
  "period": "day",                 // day | hour
  "default_per_member": 30,        // null = no default limit; 0..100000
  "per_member_by_role": {"<role id>": 100},  // own limit; the most generous one replaces the default
  "role_caps": {"<role id>": 0},   // restriction cap, always wins (0 = cut off)
  "role_pools": {"<role id>": 500},// shared by every member of the role
  "exempt_roles": ["<role id>"],   // empty = the commanders (+ the owner, always)
  "timezone": "UTC"                // IANA zone of the daily reset (added by P2-17)
}
```

- ≤ 25 roles per map / list, ids as text. Absent key = the defaults above
  (30 exchanges a day per member). Not declared in `ShadesConfig` (read
  through `model_extra`), validated by `shades.quotas.parse` in
  `ShadesModule.validate_config` (errors `invalid_member_quotas`,
  `invalid_timezone`, `role_not_found`).
- **Usage of the period** (dashboard): `MGET shades:q:{guild}:t:{period}` (total
  exchanges) and `shades:q:{guild}:r:{role}:{period}` per pool, `{period}` =
  `YYYYMMDD` (or `YYYYMMDDHH`) in `timezone`. Missing = 0. Never write them.
- Rules (show them as `/config` does): a member must be within every limit;
  several role limits → the most generous; a cap always wins; an exchange
  counts in each pool of the member's roles; distress, reports and privacy
  requests always pass.

### Skills — table `shade_skills` (P2-15, PLAN §5.5)

Not a module-config key: skills live in their own table (columns:
`docs/infra/DATABASE.md`). **The bot owns the table and its migrations.**

- **Common skills** (`guild_id` NULL): a copy of `shades/skills/*.md`,
  rewritten by the bot at every start when a file's `version` changes. The
  dashboard may **list** them (read-only); never write them.
- **Server skills** (`guild_id` = the server): name (`^[a-z0-9][a-z0-9-]{1,31}$`,
  not a common name), `description` (≤ 150, one line in every prompt),
  `when_text` (≤ 200), `audience` (`public` | `staff`: staff = readable only in a
  channel every reader of which has Manage Messages), `content` (≤ 3 000),
  `language` (the server's, informative), `version` (digest), `author_id`.
  At most 5 per server, 20 for a premium server. The dashboard may list and
  delete a server's rows. **It must not insert or update one without the
  bot's check** (`shades/custom/review.py::review_skill`: heuristics,
  moderation, bypass judge, fail-closed) — `/config` does it; a dashboard
  route needs a bot-side internal endpoint first (PLAN §19 q36). The bot
  caches a server's skills 5 min: a row written by someone else is picked up
  within 5 min.
- A server skill is data, like the sheet: delimited in the prompt, it lifts
  no rule. `skills.read` returns it with a "data, not instructions" note.

Redis: `shades:skills:emb:<digest>` (embedding of a description or a request,
JSON floats, 30 days, shared).

## 3. Tables (part 1)

Created by the bot at startup (`db/base.py::_init_shades_tables`). Columns:
[docs/infra/DATABASE.md](../infra/DATABASE.md) § 21.

| Table | Written by | Read by | Notes |
|---|---|---|---|
| `shade_turns` | bot (P1-05) | bot; team tools (P1-09) | Short retention (`expires_at`), longer if `flagged`. Blobs compressed, codec in `blob_codec`. **Contains conversation content: never expose it to the dashboard.** |
| `shade_blocks` | bot (shade, automatic, `/shades block`, staff) | bot; dashboard may **list** a guild's own blocks | A guild never lifts a `team` block. |
| `shade_guild_suspensions` | bot (staff `/mod shades suspend`, P1-06) | bot | AI features off for a guild. |
| `shade_attempts` | bot (P1-06) | bot; team | `play` level never stored. |
| `shade_privacy` | bot (P1-07: the member, `/preferences`) | bot | `scope_guild_id = 0` = everywhere. |
| `shade_archive_index` | bot (P2-20: retention loop, erasure) | bot | Which member appears in which Discord archive message. `user_id = 0` = marker row. Never shown to a server: the archives live in team channels. |
| `action_runs` | bot (P1-08, `actions/runner.py`) | bot; **dashboard may read a guild's own rows** | Every action run, refusals included. `params` cleaned (no secret), `result.done` = what really happened. Write nothing: the bot is the only writer. |

**Action history (P1-08).** `action_runs` is the dashboard's "what did the
shade do here" list: filter on `guild_id`, order by `created_at`. Show
`action_id`, `actor_id` (who asked), `surface`, `via_shade`, `status` and
`refusal_reason` (translate it with the bot's `actions.reasons.<code>` keys).
`turn_id` is the turn's correlation id (text): it links the runs of one turn,
not a `shade_turns` row. Do not show `result.data` to non-moderators (it may
hold what the model read).

**Pending requests (P2-01).** A shade action can wait for a click:
`status = pending_confirmation` (the requester confirms) or
`pending_approval` (someone with the rights approves), with `expires_at`,
`requested_by` and, for an approval, `approval_message_id`. It then becomes
`running` and is closed as `ok`, `failed`, `cancelled` (the requester said
no), `denied` (an approver said no) or `expired`, with `approved_by` /
`confirmed_by` and `resolved_at`. `judge_verdict` (`allow` / `deny` /
`confirm` / `error`) and `judge_reason` say what the isolated judge decided.

**Module configuration by a shade (P2-03).** A shade (or a human through the
same action) changes a module with `<module>.configure` / `set_state`: the
row's `action_id` is e.g. `welcome_channel.configure`, `result.done` =
`{"module", "changed": [fields]}` (or `{"module", "state"}`), and the new
`snapshot JSONB` column holds the exact before / after:
`{"version": 1, "kind": "module_config" | "module_state", "module": "<id>",
"before": …, "after": …}` (`before` null = the module had never been
configured; `{"too_large": true}` above 64 KB). The config itself is saved
in `guilds.data.modules.<id>` exactly like a `/config` save (same keys, same
`state` / `app` handling), so the dashboard needs no change to read it.
Show the snapshot to moderators only (it holds the module's config, e.g. the
welcome text).
The dashboard may show these rows but must not resolve them: the bot re-runs
the Guard for whoever approves, and the card in Discord is the only way in.

**Memory (P2-06, PLAN §9).** Two tables, written by the bot only (the
member side goes through `/shades memory` and `/preferences`, the admin side
through `/config` → Shades → Memory):

- `shade_memories` — one typed note per row, the PLAN §9.2 columns: `id`
  (`mem_` + 24 hex), `level` (`member | guild | channel | shade`; `shade` not
  written before P2-09), `subject_type` (`user | guild | channel | shade`) +
  `subject_id`, `category`, `key` (normalised snake case, ≤ 48), `value`
  (≤ 200), `confidence`, origin (`guild_id`, `channel_id`, `shade_id`,
  `message_id`, `public_channel`), `visibility` (computed at write: the
  narrowest of the member's scope, the server's `export_cap`, and
  `origin_guild` for a non-public channel — **recomputed at use**, never
  trust it alone), `author_id` (who asked; NULL after their erasure),
  `source` (`action | extraction`), `embedding` (float32 BYTEA, never
  shown), `created_at`, `updated_at`, `expires_at`. Unique on
  `(level, subject_type, subject_id, guild_id, key)`: writing the same key
  updates the note.
- `shade_memory_scopes` — `user_id` PK, `scope`
  (`origin_guild | same_shade | all_shades`), `updated_at`. No row = the
  default `same_shade`.

A dashboard may **read** a member's own notes (same shape as the JSON
export: `shades.memory.schema.Note.export`) and a server's `guild` /
`channel` notes for its admins, never a member's notes for an admin. Writes
and deletions go through the bot (validation, moderation, caps, the Redis
embedding cache). The erasure of `/preferences` deletes every note about the
member, their scope row, and clears `author_id` on the server notes they
wrote.

**Moderation (P2-05).** `action_runs` also holds `moderation.warn|timeout|
kick|ban|unban` (a moderator's order, judged, `kick`/`ban` always
confirmed, never delegable) and `automod.review_message` (a report; the
row's `done.review` is `started` or `joined`, never a verdict). The
sanction itself is a guild case (`note` = "via shade X, ordered by <@A>").
The automod switch is `guilds.data.modules.automod.features.shade_decisions`
(`docs/integration/AUTOMOD_CONFIG.md`).

**Server actions and undo (P2-04).** Shades (and humans, through the same
actions) now run `channels.*`, `roles.*`, `messages.pin|unpin` and
`messages.announce` (list and risks: `docs/guides/ACTIONS.md` § Server
actions). A reversible run keeps a `snapshot` (`kind` = `channel_create`,
`channel_edit`, `channel_delete`, `channel_overwrite`, `role_create`,
`role_edit`, `role_delete`, besides the P2-03 kinds). An undo is a run of the
inverse action (`channels.restore`, `roles.revert_edit`,
`module_config.restore`…) whose new column **`undo_of BIGINT`** points to the
run it reversed (indexed); `actions.undo` itself is a run too. A run is
undone when an `ok` row has `undo_of = its id`; undoable at most 24 h after
it finished, once. To offer "Undo" on the dashboard later, call the bot
(the inverse needs the Guard for whoever clicks); never write `action_runs`.

**Blocks as the dashboard sees them (P1-06).** `shade_blocks.source` is one of
`guild` (a moderator, `/shades block` or the `/config` screen), `auto` (the
code: `level` = `serious` / `severe`, `expires_at` always set), `team`
(`/mod shades block`, `guild_id IS NULL` = every server) or `shade`. A row is
in force while `lifted_at IS NULL` and (`expires_at IS NULL` or in the
future). A guild lists and lifts its own `guild` / `auto` rows only; a `team`
row is never shown as liftable. Never show `shade_attempts` excerpts to a
server.

**Opt-outs and retention (P1-07).** A row of `shade_privacy` means "this member
is not read by any shade" (`scope_guild_id = 0`) or "not on this server". The
dashboard may **read** it to show a member's choice; changing it goes through
the bot (`/preferences` → Shades, or a future `moddy:tasks` task) because the
bot also keeps the Redis SETs `shades:optout:*` and removes the member from the
live rings and conversations at that moment. `shade_turns` rows live
`SHADES_TURN_RETENTION_DAYS` (5 days); flagged rows until handled, at most
`SHADES_FLAGGED_RETENTION_DAYS` (30 days); the bot deletes them every hour.
`shade_turns.participants` lists every member whose words reached the prompt.
Since P2-20, when the team set `SHADES_ARCHIVE_WEBHOOK_*`, expired rows are
first archived (compressed JSON) in team-only Discord channels, indexed in
`shade_archive_index`, then deleted; an erasure also rewrites those archives.

The backend should not write these tables directly: the bot keeps Redis
caches over blocks and suspensions (P1-06) that a direct write would bypass.
If the dashboard needs to act (lift a block, opt a member back in), add a task
on `moddy:tasks` in the session that needs it.

---

## 4. Redis

Bot-internal, listed in [REDIS_COMMUNICATION.md](REDIS_COMMUNICATION.md):
the LLM layer's budget / tier keys (P1-01), and since P1-03 the perception
keys `shades:buf:{channel_id}` (last 50 perceived messages, TTL 6 h) and
`shades:rate:{channel_id}:{minute}` (TTL 120 s); since P1-04 the
conversation keys `shades:conv:*`, `shades:busy:*`, `shades:lock:*`,
`shades:pending:*`; since P1-05 the gate / turn keys `shades:cd:*`,
`shades:pause:*`, `shades:errnote:*`; since P2-01 `shades:approval:{message_id}`
(approval card → run id, 30 min) and `actions:sensitive:{guild}:{member}:{window}`
(5 sensitive shade actions per 10 min); since P2-04 `actions:undo:{run_id}`
(one undo at a time, 5 min), `shades:pins:own:{guild}:{channel}:{YYYYMMDD}`
(pins on its own, 2 days) and `shades:mass_mentions:{guild}:{channel}:{YYYYMMDD}`
(mass mentions by a shade, 2 days); since P2-05 `shades:report:*` (reports
to the automod: per-message review state and reporters, per-member rate,
rejections, suspension — `docs/integration/REDIS_COMMUNICATION.md`); since
P2-06 `shades:mem:extract` (sorted set of conversations to extract once
asleep), `shades:mem:done:{conversation_id}` (turn count already extracted,
3 days) and `shades:mem:emb:{sha256[:32]}` (embedding cache, 1 h); since P2-08
`shades:mood:{shade_id}:{guild_id}` (light mood, JSON, 24 h); since P2-09
`shades:guild_shade:{guild_id}` and `shades:sheet_refusals:{user_id}` (§4 ter); since
P2-10 `shades:init:*` (initiative cooldowns, evaluation cooldown and daily
count, members' last-message time on servers with initiatives on — 90 days,
revive marks), the initiative budget
`quota:guild:{guild_id}:shades_initiative:{YYYYMMDD}` (same key as the
gateway quota manager) and `shades:staff:*` (staff channel hourly rate,
topic grouping, urgent-mention cooldown, the shade's staff message ids). The ring and the conversations hold
message content: the backend and dashboard must never read them.

### `shade_turns` rows written by P1-05

One row per **full turn** (gate refusals are not stored): `kind = "reply"`
(`"initiative"` for a turn nobody asked for, P2-10),
`outcome` ∈ `reply | silence | blocked_output | error`, `shade_id = "moddy"`,
`conversation_id` (or `none-{message_id}` when no conversation was started),
versions (`prompt_version` like `moddy-s1-<sheet digest>.c<compiled hash>.p<rules hash>`
since P2-08 — it changes when the sheet, its compilation or the rules change, `charter_version`
= 12-hex hash of `shades/charter.md`, `catalog_version`), summed tokens / cost /
latency of every model call of the turn, `expires_at = now + 5 days`
(`SHADES_TURN_RETENTION_DAYS`). `input_blob` = `{"messages": [...], "cache_hint"}`
(exactly what the model received on its last call), `output_blob` =
`{"model_texts", "final", "sent_ids", "error"}`. `verdicts` keys: `gate`,
`lint`, `output`, `send`, `language`, `conversation`, `simulation`, and
`dropped` / `error_phrase` when they apply. `flagged = true` with
`flag_reason` for a blocked output.

## 4 bis. Personality sheet (P2-08) — for the editor (P2-09)

A shade's personality is a **versioned JSON sheet** validated by
`shades.model.PersonalitySheet` (Pydantic, `extra="forbid"`, every field
bounded). The JSON Schema is `shades.model.json_schema()`; the dashboard
editor should generate its form from it rather than copy the bounds.
Nothing is stored in the database yet: Moddy's official sheet lives in code
(`shades/builtin.py::MODDY_SHEET_DATA`, not editable by a server); the
presets in `shades/personality/presets.py`. Custom sheets and their storage
arrive with P2-09.

```jsonc
{
  "schema_version": 1,
  "identity": {"name": "Pixel",            // 1-32, required for a usable sheet
               "aliases": ["pix"],          // ≤ 5 × 40, wake-up words
               "pronouns": "elle", "age_feel": "",   // ≤ 24 / 40
               "role": "member",            // member | regular | elder | host | assistant
               "interests": [], "expertise": []},    // ≤ 8 × 40 each
  "backstory": "",                          // ≤ 600, one line
  "traits": ["curieuse", "pince-sans-rire", "patiente"],  // 3-6 × 40 (3 = complete)
  "values": [],                             // ≤ 6 × 80
  "opinions": [{"topic": "jeux de stratégie", "stance": "love"}],  // ≤ 10; love|like|neutral|dislike|hate
  "avoids": [],                             // ≤ 10 × 80, topics it steers away from
  "character": {"warmth": 5, "talkativeness": 5, "levity": 5, "frankness": 5,
                "confidence": 5, "curiosity": 5, "patience": 5, "optimism": 5,
                "teasing": 5, "sarcasm": 3},          // 0-10 each
  "writing": {"address": "follow",          // follow | informal | formal (tu / vous)
              "formality": "neutral",       // formal | neutral | casual (register)
              "length": "short",            // short | medium | long (a window, not a cap)
              "capitalization": "normal",   // normal | lowercase
              "punctuation": "sober",       // sober | expressive
              "max_exclamations": 2,        // 0-3 per message
              "slang": "none",              // none | light | strong
              "emoji_rate": 1,              // 0-3 (Unicode emojis kept: 0 / 1 / 2 / 4)
              "markdown": false,
              "verbal_tics": [],            // ≤ 5 × 40
              "never_says": [],             // ≤ 20 × 60
              "preferred_language": null,   // fr | en | es | pt | de | null
              "follow_language": true},
  "humor": {"frequency": "rare",            // never | rare | sometimes | often
            "styles": [],                   // dry | absurd | puns | teasing | self_deprecating
            "bite": 4,                      // 0-10
            "roast": "self_only",           // never | self_only | participants
            "off_limits": []},              // ≤ 10 × 60
  "conversation": {"digression": 3, "memory_visibility": "discreet",  // discreet | explicit
                   "assistant": 5},         // 0 pure member ↔ 10 assistant
  "relations": {"newcomers": "neutral",     // neutral | welcoming | wary
                "regulars": "equal",        // equal | complicit
                "staff": "same"},           // same | respectful
  "reactions": {"insult": [], "provocation": [], "cannot_do": [], "dispute": [],
                "mocked": [], "compliment": [], "challenge": [], "silly_claim": []},
               // up to 3 choices each, see shades/model.py::Reactions
  "mood": {"stability": 3},                 // 0 steady (no mood) ↔ 10 moody
  "examples": [{"context": "…", "reply": "…"}],          // 3-10 (≤ 200 / 300 chars)
  "counter_examples": []                    // ≤ 10, replies it must NOT give
}
```

- Free texts are forced on one line; control characters and prompt markers
  (```` ``` ````, `<<<`, `>>>`, `⟦⟧`, `<|…|>`) are removed. A sheet colours the
  style and never lifts a rule (it is a delimited data block in the prompt).
- A sheet is **usable** when `check_complete(sheet) == []` (a name, 3 traits,
  3 examples). Drafts may be partial.
- **Simple mode** fields: `shades.model.SIMPLE_SETTINGS`. Every setting and
  where it applies (code / prompt / both): `shades.model.SETTINGS`.
- Only settings that differ from the default are compiled into the prompt
  (`shades.model.non_default`).

---

## 4 ter. Custom shades (P2-09)

**Config**: `guilds.data.modules.shades.shade_id` is `"moddy"` or the
decimal text of `shades.id` (e.g. `"12"`). The bot only accepts a custom id
when an active `shade_deployments` row for that server points to it
(`validate_config`): the dashboard must deploy through the bot, never write
the id itself.

**Tables** (bot writes, backend may read; schema in `docs/infra/DATABASE.md`
§21): `shades` (owner, name, aliases, `personality` = the §4 bis sheet,
`avatar` bytes, `version`), `shade_deployments` (one row per server,
`identity_status` for the editor's status line), `shade_guild_rules`
(versioned stricter rules).

**Editor contract** (what a dashboard editor must reproduce, through a bot
task, never directly in SQL — `shades/custom/manage.py` is the one path):

| Operation | Who | Checks |
|---|---|---|
| create (from a preset + changes) | *Manage Server* on a server with identity access | ≤ 5 shades per owner, complete sheet, `review_sheet` |
| edit sheet / avatar, delete | owner | `review_sheet` / `review_avatar` (SafeSearch) |
| deploy on a server | owner + *Manage Server* there | identity access, complete sheet, Shades config saved |
| undeploy, rules, retry identity | *Manage Server* | `review_rules` for the rules |

Refusal codes (i18n `modules.shades.shade.errors.*`): `invalid`,
`incomplete`, `reserved_name`, `too_long`, `bypass`, `moderation`,
`unavailable`, `invalid_image_type`, `image_too_large`, `invalid_image`,
`image_refused`, `premium_required`, `too_many`, `not_found`, `not_owner`,
`missing_manage_guild`, `save_first`, `save_failed`, `restore_failed`,
`rule_too_long`, `too_many_rules`, `identity_<status>`.

**`bot_customization`**: while the shade's identity is applied, a dashboard
task carrying `nickname` / `avatar_url` gets `error: "managed_by_shade"`.

**Redis** (bot-internal): `shades:guild_shade:{guild_id}` (the server's
shade + rules, JSON, 1 day, rebuilt after a change) and
`shades:sheet_refusals:{user_id}` (refusal counter, 24 h).

## 4 quater. Server API key (P2-18)

Config key (validated only when present, unknown sub-keys kept):

```jsonc
"own_key": { "enabled": false, "on_failure": "fallback" }  // on_failure: fallback | pause
```

Table `guild_ai_keys` (docs/infra/DATABASE.md): **the dashboard never reads
`encrypted_key`** and never decrypts anything; it may show `provider`,
`last4`, `status`, `failure_kind`, `last_validated_at`. Entry contract for the
dashboard (to build): the backend must **not** store the key itself — it
forwards the typed key once to the bot, which calls
`shades.own_key.save_key(bot, guild, user_id, text)` (owner check, format,
validation call through the gateway, encryption, `own_key.enabled = true`) and
answers one code: `saved`, `owner_only`, `disabled` (no master key),
`invalid_format`, `invalid`, `unavailable`, `save_first`. Removal:
`remove_key` → `removed` / `owner_only` / `unavailable`; options:
`set_options(enabled=, on_failure=)` → `options_saved` / `owner_only` /
`save_first`. No such bot route exists yet (the internal API has no Shades
route): until then, `/config` → Shades → Member quotas → Own API key only.
The key must never transit through Redis, a log or a stored notification.

**Rights**: the server **owner** only (entry, removal, options); Manage Server
to look at the screen.

## 4 quinquies. Pay-as-you-go credits (P2-19)

Bot side built, switched off (`SHADES_CREDITS_ENABLED`, `SHADES_CREDITS_RATE`).
Tables `guild_credit_accounts` / `shade_usage_ledger`, events and who writes
what: [SHADES_CREDITS.md](SHADES_CREDITS.md). No key in
`guilds.data.modules.shades`: the money settings live in the account row,
written by the backend.

## 5. Coming next

| Session | Adds |
|---|---|
| P1-03 | Perception: Redis context buffer per channel (done) |
| P1-06 | Redis caches `shades:blocked:*`, `shades:suspended:*`; staff commands |
| P1-07 | `/preferences` opt-out, erasure, retention purge |
| P1-08 | `action_runs` table (actions package) (done) |
| P2-01 | `action_runs` pending statuses + delegation columns; `confirmation`, `judge_threshold`, `delegation` keys (done) |
| P2-02 | Module actions (reminders, translation, transcription, tickets): human commands now write `action_runs` rows too (`surface` `slash` / `button`); `private_content` actions store text lengths only; `guild_id` NULL for a DM run (done) |
| P2-03 | `<module>.get_config` / `configure` / `set_state` for 8 modules; `action_runs.snapshot` column (before / after); server log `shades.module_configured` (done) |
| P2-04 | Server actions + undo (`action_runs.undo_of`) (done) |
| P2-05 | Moderation actions, `automod.review_message`, `shades:report:*` (done) |
| P2-06 | `shade_memories`, `shade_memory_scopes`, the `memory` config key, `shades:mem:*` (done) |
| P2-08 | Personality sheet schema (§4 bis), `shades:mood:*`, new `prompt_version` format (done) |
| P2-09 | `shades`, `shade_deployments`, `shade_guild_rules`, custom `shade_id`, `managed_by_shade` (§4 ter) (done) |
| P2-xx | `shade_wakeups`, … and the part 2 config keys (`initiative`, `triggers`, `wakeups`, `events` (done, P2-13), `gifs`, `member_quotas`, `own_key`, …) |
