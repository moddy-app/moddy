# Redis — Inter-Service Communication

> How the bot talks to the backend and to external services (e.g. `moddy-feeds`)
> over the **shared Redis** instance, and how to wire up a **new** service the
> same way.

---

## 1. The shared Redis instance

The bot, the backend, and external services (`moddy-feeds`, …) all point at
the **same Redis** (`REDIS_URL` / `REDIS_PASSWORD`, Railway env vars —
`config.py`). There is no per-service Redis: everyone reads/writes the same
keyspace, so **namespacing prevents collisions** (see §5).

The bot's connection is created once in `bot.py::_setup_redis()` and exposed
as `bot.redis` (a `redis.asyncio` client, `decode_responses=True`):

```python
# bot.py
self.redis = aioredis.from_url(REDIS_URL, password=REDIS_PASSWORD, decode_responses=True)
await self.redis.ping()
asyncio.create_task(self._listen_pubsub())
asyncio.create_task(self._consume_task_stream())
```

If `REDIS_URL` is unset or the connection fails, `bot.redis` stays `None` —
**every** piece of code that touches Redis must guard for that (`if not
self.redis: ...`) instead of assuming it's connected. `FeedsClient` and
`GlobalSanctionService` both do this.

---

## 2. The three communication patterns

Redis is used for three distinct jobs. Pick the right one — don't reuse
Pub/Sub for something that must never be lost, and don't use a Stream for a
plain cache value.

### a) Pub/Sub — fire-and-forget notifications

For events the bot can safely miss if it's momentarily offline: config
reload, cache invalidation, "something changed, go re-read the DB".
No persistence, no replay, no acknowledgement.

- The bot subscribes once in `bot.py::_listen_pubsub()` to a fixed set of
  channels and dispatches by channel name / `type` field.
- Publishing is a single `redis.publish(channel, json.dumps(payload))` call.

### b) Streams (+ consumer groups) — guaranteed, ordered delivery

For anything the bot **must** eventually process, even if it was down when
the event was produced: task queues, command/reply RPC, notification feeds.

- A **plain stream + last-processed-id key** (`XADD` / `XREAD`) is enough for
  a single consumer that must resume where it left off (`moddy:tasks`).
- A **consumer group** (`XGROUP CREATE` + `XREADGROUP` + `XACK`) is needed
  when you want at-least-once delivery with explicit acknowledgement, or
  multiple bot processes sharing the load (`notifications:queue`).
- **Request/reply over a stream** (used for the feeds service commands) is a
  stream both sides can produce/consume, correlated by a `request_id` UUID:
  the caller `XADD`s a command with a `request_id`, then awaits a future
  that gets resolved when a reply carrying the same `request_id` shows up on
  the replies stream (with a timeout — never wait forever).

### c) Plain keys — cache, counters, health

- **Cache with TTL**: `guild:{id}:config`, `discord:guild:{id}:channels`, …
  — owned by whoever writes it, read-only for the other side.
- **Counters**: `gateway/quota.py` uses `quota:{scope}:{key}:{type}:{date}`
  daily counters (`INCR` + `EXPIRE`) for AI/API quota tracking.
- **Heartbeat / health**: a service sets a short-TTL key it refreshes
  periodically; other side checks `EXISTS` to know if it's alive
  (`feeds:heartbeat`, TTL ~90s, checked by `FeedsClient.is_service_alive()`).

---

## 3. Current inventory

### Pub/Sub channels

| Channel | Direction | Purpose |
|---|---|---|
| `moddy:bot` | Backend → Bot | Generic events: `config_updated`, `module_updated`, `settings_updated`, `premium_activated`, `payment_failed`, `stripe_action_result`, … (`bot.py::_handle_bot_event`). `settings_updated` covers `guilds.data.settings` (today: the server language, see [SERVER_LANGUAGE.md](../guides/SERVER_LANGUAGE.md)) — it drops the cached value and re-posts the panels written in that language. A config event carrying a `module_id` also re-applies that module's Discord side (panel, permissions) and acks on `moddy:dashboard` — see [ALTGUARD_INTEGRATION.md §5](ALTGUARD_INTEGRATION.md). `stripe_action_result` is the signed reply to a `stripe_action` request below, routed to `bot.stripe_admin.handle_reply()` and correlated by `request_id` |
| `moddy:subscription:updates` | Backend → Bot | Premium subscription cache invalidation + DM triggers (`bot.py::_handle_subscription_event`), incl. `notify_invoice` — one Stripe invoice, trials at 0 included (`services/invoice_notifier.py`, see [SUBSCRIPTION_SCHEMA.md](SUBSCRIPTION_SCHEMA.md) §3) |
| `moddy:blacklist:updates` | Backend/Bot → Bot | Global-sanction cache invalidation (`bot.py::_handle_blacklist_event`) |
| `moddy:dashboard` | Bot → Backend | Bot-originated notifications to the dashboard, incl. `social_subscribe_result`, `module_config_applied`, `create_stripe_customer` (`/manage stripecreate` — fire-and-forget, backend listener in `app/redis/stripe_events.py` creates the Stripe customer, idempotent on `stripe_customer_id`), `stripe_action` (`/manage stripe cancel/resume/refund/trial` — HMAC-SHA256 signed with `TASK_STREAM_SECRET`, replied to on `moddy:bot` as `stripe_action_result` correlated by `request_id`; see `services/stripe_admin_client.py` for the exact canonicalization/signing contract, which mirrors but is distinct from the `moddy:tasks` one in [TASK_SIGNATURE.md](TASK_SIGNATURE.md)) etc. |
| `moddy:sanctions` | Bot → Backend | Global sanction lifecycle events (`apply`/`lift`/`halt`/`resume`/`execute`) — `services/global_sanction_service.py::SANCTION_CHANNEL` |
| `moddy:staff` | Bot → Backend | A staff rank changed: `staff_ranked` / `staff_unranked` / `staff_updated` (`services/staff_events.py`). Feeds Discord **linked roles** — the backend re-reads `staff_permissions` and republishes the `team` boolean, so the message must go out **after** the write. It carries an id, never a state: `roles` is context for the backend logs, and a forged message can only trigger a republication that recomputes the truth. Fire-and-forget; a lost one is caught by the backend's 6 h resync — see [LINKED_ROLES.md](../features/LINKED_ROLES.md) |
| `altguard:verdict` | AltGuard service → Bot | One verdict per finished verification (`bot.py::_handle_altguard_verdict` → `cogs/altguard.py`). `enforced=false` means shadow mode: log, apply nothing — see [ALTGUARD.md](../features/ALTGUARD.md) |
| `minibots:control` | Moddy (+ staff) → mini-bots process | `release` (take a module's panel down before Moddy adopts it, acked on `minibots:ack:<request_id>`), `reload_guild`, `restart`, `query` (staff info commands: `guilds`, `mutual_guilds`, `guild_info`, `create_invite`, answered on the same ack key). Idempotent and non-destructive, unsigned — see [MINIBOTS.md §5](../features/MINIBOTS.md) |
| `altguard:membership` | Bot → AltGuard service | Membership transitions (`active`/`left`/`kicked`/`banned`) feeding AltGuard's scoring (`services/altguard_client.py`) |

### Streams

| Stream | Producer | Consumer | Notes |
|---|---|---|---|
| `moddy:tasks` | Backend | Bot | Critical guaranteed tasks (`update_panel`, `send_announcement`, `social_subscribe`, …). Plain `XREAD` + `moddy:tasks:last_id` key to resume (`bot.py::_consume_task_stream`). **Every entry is HMAC-SHA256 signed** — unsigned or invalid entries are skipped, see [TASK_SIGNATURE.md](TASK_SIGNATURE.md). `update_panel` is the durable twin of a `moddy:bot` config push — use it when a save must survive the bot being down |
| `feeds:commands` | Bot | `moddy-feeds` service | `subscribe` / `unsubscribe` commands, correlated by `request_id` |
| `feeds:replies` | `moddy-feeds` service | Bot | Replies to `feeds:commands`, correlated by `request_id`, 10s timeout (`services/feeds_client.py`) |
| `notifications:queue` | `moddy-feeds` service | Bot (consumer group `discord-bot`) | Normalized notification events, `XACK`ed unconditionally (service dedups) |

### Plain keys

| Key | Owner | Purpose |
|---|---|---|
| `session:{token}` | Backend | User sessions (bot: read-only) |
| `guild:{id}:config`, `discord:guild:{id}:{info,channels,roles,emojis}` | Backend | Discord/DB cache, short TTL |
| `moddy:bot_guilds` | Backend (invalidated by Bot) | Guild list cache — bot deletes it on `on_guild_join`/`on_guild_remove` |
| `moddy:tasks:last_id` | Bot | Resume point for `moddy:tasks` |
| `task:seen:{task_id}` | Bot | Anti-replay marker for `moddy:tasks`, `SET NX EX 600` ([TASK_SIGNATURE.md](TASK_SIGNATURE.md)) |
| `feeds:heartbeat` | `moddy-feeds` service | Health check, TTL ~90s |
| `quota:{scope}:{key}:{type}:{date}` | Bot (`gateway/quota.py`) | Daily API quota counters |
| `stats:hll:{metric}:{scope}:{id}:{day}` | Bot (`stats/service.py`) | HyperLogLog of distinct people per day, TTL 3 days. Never holds a list of ids — the daily rollup reads `PFCOUNT` and stores one number ([STATS.md](../infra/STATS.md)) |
| `automod:avatar:{asset key}`, `automod:pseudo:{sha1}[:{indications digest}]`, `automod:pseudo:allow:{sha1}`, `automod:profile:allow:{guild}:{subject}`, `automod:profile:done:{guild}:{user}:{subject}`, `automod:profile:share:{guild}:{day}` | Bot (`services/automod_profile_service.py`, `automod_image_service.py`) | Automod member-profile caches (profile image verdicts 30 d, name verdicts 30 d), team/appeal allow markers (30 d / 90 d), idempotence markers (7 d / 24 h) and the per-guild daily SafeSearch share (2 d). Pure caches/counters, no other service reads them ([AUTOMOD_CONFIG.md §9](AUTOMOD_CONFIG.md)) |
| `automod:budget:{guild}:{day}`, `automod:budget:cap:{guild}` | Bot (cap overridable by Backend) | Automod per-guild daily nano budget counter / soft-cap override ([AUTOMOD.md §5.3](../features/AUTOMOD.md)) |
| `minibots:status`, `minibots:apps` | Mini-bots process | Per-app health (30 s heartbeat, `silent` after 90 s) and the public app registry (name, modules, web surfaces) read by `/dev minibots` and the backend ([MINIBOTS.md §5](../features/MINIBOTS.md)) |
| `minibots:ack:{request_id}`, `minibots:transfer:{guild}:{module}` | Mini-bots process / Moddy | Release/query answer (list, TTL 60 s) and transfer lock (`SET NX EX 60`) |
| `minibots:emojis:{app}`, `minibots:cmdhash:{app}` | Mini-bots process | Source Moddy emoji id of each copied emoji (re-copy when replaced) and the last command-sync fingerprint |
| `gateway:llm:catalog` | Team / staff tooling (read by Bot, `gateway/llm/catalog.py`) | Optional full LLM catalogue (JSON) overriding `gateway/llm/catalog.json` without a redeploy. Re-read every 60 s; invalid → ignored (logged), the file stays in force ([API_GATEWAY.md](../infra/API_GATEWAY.md) → Neutral LLM layer) |
| `shades:budget:{guild}:{YYYYMMDD}`, `shades:budget:global:{YYYYMMDD}` | Bot (`gateway/llm/tiers.py`) | Daily AI spend in integer micro-dollars (`INCRBY`), per server and global, UTC day, TTL 48 h. Drives the usage tiers |
| `shades:tier:{guild}:{YYYYMMDD}` | Bot (`gateway/llm/tiers.py`) | Last usage tier of a server (1–5), for hysteresis. TTL 48 h |
| `shades:buf:{channel_id}` | Bot (`shades/perception.py`) | Shades context ring buffer: the last 50 perceived messages of a channel (thread / forum post = its own channel), newest first, compact JSON (`PerceivedMessage.to_json`, `"v": 1`). `LPUSH` + `LTRIM 0 49`, TTL 6 h refreshed on each push. Holds message content: no other service reads it |
| `shades:conv:{channel_id}` (SET), `shades:conv:{channel_id}:{conv_id}` (JSON, `"v": 1`) | Bot (`shades/conversations.py`) | Shades conversations of a channel (index + one key each): participants and their attention, bounded verbatim transcript, rolling summary, chapter. TTL = sleep + resume window (~76 min), refreshed on write; index capped at 8 per channel. Holds message content: no other service reads it |
| `shades:busy:{channel_id}` | Bot (`shades/conversations.py`) | Present while the channel is in busy mode (hysteresis), TTL 180 s |
| `shades:lock:{key}`, `shades:pending:{key}` | Bot (`shades/conversations.py`) | One Shades turn at a time per conversation (`SET NX PX`, 60 s, released in `finally`) and the message ids that arrived during it (list, ≤ 20). `key` = conversation id, or `new:{channel_id}:{author_id}` before one exists |
| `shades:asks:{key}`, `shades:asks` (set) | Bot (`shades/conversations.py`) | The latest message for the shade that arrived while a turn was answering (JSON: perceived message, attachment, wake signal, author, time; 5 min), answered right after the turn or by the 30 s sweep when the turn died; the set indexes the keys with an ask |
| `shades:cd:c:{channel_id}:{epoch_minute}`, `shades:cd:g:{guild_id}:{epoch_minute}`, `shades:cd:notice:{c\|g}:{id}` | Bot (`shades/gate.py`) | Shades turn cooldowns: full turns per channel / guild per minute (`INCR`, TTL 120 s) and the "one sober notice" flag (`SET NX EX 300`) |
| `shades:pause:{guild_id}:{YYYYMMDD}` | Bot (`shades/gate.py`) | Tier 5 "back tomorrow" notice already sent today (`SET NX`, TTL 26 h) |
| `shades:errnote:{channel_id}:{conv_id or author_id}` | Bot (`services/shades_service.py`) | Provider-error phrase already said in this conversation (`SET NX`, TTL 1 h) |
| `shades:block:{guild_id}:{user_id}`, `shades:block:global:{user_id}` | Bot (`shades/blocks.py`) | Cache of the `shade_blocks` in force (JSON `{"sources": [...]}`), TTL = until the latest `expires_at`, none for a permanent block. Rewritten from the database on every block / unblock. The source of truth stays PostgreSQL |
| `shades:suspended:{guild_id}` | Bot (`shades/blocks.py`) | Guild suspended from AI features (`shade_guild_suspensions`), TTL aligned on `expires_at`. Read by the perception and by the gateway before any AI call |
| `shades:blocks:loaded`, `shades:blocks:loading` | Bot (`shades/blocks.py`) | Marker: the two caches above were filled from the database (no TTL; missing after a flush → rebuilt once, lock TTL 120 s) |
| `shades:blocked_notice:{guild_id}:{user_id}` | Bot (`shades/blocks.py`) | "Not answering you for a while" already said to an auto-blocked member (`SET NX`, TTL 7 days) |
| `shades:refusal:{guild_id}:{fingerprint}` | Bot (`shades/safety.py`) | Refusal cache: the same normalised request is refused again without a model call (TTL 10 min) |
| `shades:abuse:inj:{g}:{u}`, `shades:abuse:pattern:{g}:{fp}` (SET), `shades:abuse:rate:{g}:{u}:{minute}`, `shades:abuse:last:{g}:{u}`, `shades:abuse:weary:{g}:{u}`, `shades:abuse:blocks:{g}:{u}` | Bot (`shades/abuse.py`) | Attempt classification counters: injections of a member (1 h), same technique across members (10 min), turns per minute (flood), identical request streak (10 min), "weary" flag (30 min), automatic blocks already posed (30 days) |
| `shades:alert:dedup:{g}:{u}:{category}`, `shades:alert:count:{g}:{YYYYMMDD}` | Bot (`shades/abuse.py`) | Team alert deduplication (30 min) and per-server daily cap (TTL 48 h) |
| `shades:bufs:{guild_id}` | Bot (`shades/perception.py`) | SET of the channel ids of a guild that have a ring (TTL 6 h, like the rings). Lets an opt-out / erasure find a member's ring entries without a SCAN |
| `shades:optout:global`, `shades:optout:{guild_id}` | Bot (`shades/privacy.py`) | SETs of user ids not read by the shades everywhere / on that server. Cache of `shade_privacy`, read by the perception for every message (no SQL) |
| `shades:optout:loaded`, `shades:optout:loading` | Bot (`shades/privacy.py`) | Marker: the opt-out SETs were rebuilt from the database (missing after a flush → rebuilt once, lock TTL 120 s) |
| `shades:rate:{channel_id}:{epoch_minute}` | Bot (`shades/perception.py`) | Messages perceived in a channel during one minute (`INCR`), TTL 120 s. Busy-channel signal for the conversation engine |
| `actions:undo:{run_id}` | Bot (`actions/undo.py`, P2-04) | One undo at a time per action run (`SET NX EX 300`): two clicks never recreate a role twice. Kept after a successful undo until it expires (the audit row is written in the background); released when the inverse is refused. Redis down = no undo (fail-closed) |
| `shades:pins:own:{guild}:{channel}:{YYYYMMDD}` | Bot (`services/server_actions_impl.py`, P2-04) | Pins a shade made on its own in a channel today (`INCR`, TTL 2 days), capped by the server's `pins.max_per_channel_day`. Redis down = no pin on its own |
| `shades:mass_mentions:{guild}:{channel}:{YYYYMMDD}` | Bot (`services/server_actions_impl.py`, P2-04) | `@everyone` / `@here` / role pings sent by a shade in a channel today (`INCR`, TTL 2 days), at most 3. Redis down = no mass mention |
| `shades:report:msg:{guild}:{message}` / `shades:report:reporters:{guild}:{message}` | Bot (`services/automod_review.py`, P2-05) | A message a shade submitted to the automod: review state (`SET NX`, `pending` → `cleared` / `decided` / `skipped`, 24 h) and the set of reporters (24 h). Ten reports = one review |
| `shades:report:rate:{guild}:{user}:{hour}` | Bot (P2-05) | Reports by a member this hour (`INCR`, TTL 2 h), at most 5 |
| `shades:report:rejected:{guild}:{user}` / `shades:report:suspended:{guild}:{user}` | Bot (P2-05) | Rejected reports (cleared by the automod, 7 days); at 3, the member cannot report through a shade for 24 h. Redis down = no report (fail-closed) |
| `shades:mem:extract` | Bot (`shades/memory/extract.py`, P2-06) | Sorted set of conversations to extract memory notes from once asleep (member `{channel}:{conversation}`, score = when it should be asleep); at most 5000 (the oldest go); claimed with `ZREM` |
| `shades:mem:done:{conversation_id}` | Bot (P2-06) | Turn count already extracted for that conversation (TTL 3 days): one extraction per conversation state |
| `shades:search:{guild_id}:{sha256[:24]}` | Bot (`services/message_search.py`, P2-07) | Raw trimmed hits of one normalised message search (JSON: ids + ≤ 600 chars of content), TTL 120 s; filtered again on every use |
| `shades:search:pending:{guild_id}` | Bot (P2-07) | Discord answered `202` (search index not ready): no search for 5-60 s (`retry_after`, bounded) |
| `shades:search:quota:{guild_id}:{YYYYMMDD}` | Bot (P2-07) | Discord search calls of the day for that guild (INCR, TTL 48 h); limit 50 |
| `shades:mem:emb:{sha256[:32]}` | Bot (`shades/memory/store.py`, P2-06) | Memory embedding cache (base64 float32), TTL 1 h. Fingerprint of the text only, no content stored as key |
| `shades:mood:{shade_id}:{guild_id}` | Bot (`shades/personality/mood.py`, P2-08) | Light mood of a shade on a server: JSON `{"energy", "mood", "at"}`, both in `[-1, 1]`, decays to neutral (half-life 3 h), TTL 24 h. Written only when a turn carried a signal (busy, laughter, thanks, hostile); Redis down = neutral |
| `shades:guild_shade:{guild_id}` | Bot (`shades/custom/resolve.py`, P2-09) | The server's shade (custom sheet or Moddy) + its stricter rules, JSON schema 1, TTL 1 day, refreshed after 1 h, rebuilt on every change; read on the wake path instead of SQL (process LRU 60 s in front) |
| `shades:init:cd:c:{channel_id}` / `shades:init:cd:g:{guild_id}` | Bot (`shades/initiative.py`, P2-10) | Initiative cooldowns per channel / per server (intensity: 20 min – 4 h / 5 min – 1 h), `SET NX` claimed when an initiative is taken |
| `shades:init:eval:{channel_id}`, `shades:init:evals:{guild_id}:{YYYYMMDD}` | Bot (P2-10) | One `gate_initiative` evaluation per channel per 2–15 min; daily evaluations per server (26 h) |
| `shades:init:seen:{guild_id}:{user_id}` | Bot (P2-10) | A member's last message time (epoch s), **only on servers with initiatives on**, TTL 90 days: the "back after a long absence" kind |
| `shades:trig:cd:c:{channel_id}:{word}`, `shades:trig:cd:m:{guild_id}:{user_id}:{word}` | Bot (`shades/triggers.py`, P2-11) | Trigger cooldowns per channel / per member (`SET NX EX`, the trigger's own seconds), claimed after the draw |
| `shades:trig:hour:{channel_id}:{epoch_hour}` | Bot (P2-11) | Canned replies sent in the channel this hour (`INCR`, cap 6, ~1 h) |
| `shades:emo:{guild_id}` (ZSET) | Bot (`shades/server_emojis.py`, P2-14) | Server emoji uses counted from perceived messages (≤ 50 kept, 30 days) |
| `shades:gif:recent:{guild_id}`, `shades:gif:cd:{channel_id}`, `shades:gif:day:{guild_id}:{day}` | Bot (`shades/gifs.py`, P2-14) | Last 10 GIFs sent (7 days), per-channel cooldown, daily count (2 days) |
| `shades:jokes:pool:*`, `shades:jokes:told:{guild_id}` (ZSET), `shades:jokes:ok:*`, `shades:jokes:adapt:*` | Bot (`services/jokes_service.py`, P2-14) | Joke pools per source / language (24 h), jokes told per server (60 days), moderation verdicts (30 days), LLM adaptations (90 days, global) |
| `shades:trig:serious:{channel_id}` | Bot (P2-11) | Serious conversation (distress note, a sanction in a turn): canned replies silent 1 h |
| `shades:trig:nick:{guild_id}:{word}` (SET), `shades:trig:nicknoted:{guild_id}:{word}` | Bot (P2-11) | Members who called the shade by this nickname (7 days); the "suggest it" note given once |
| `shades:init:revive:{channel_id}` | Bot (P2-10) | "Revive a dead channel" at most once a day per channel |
| `quota:guild:{guild_id}:shades_initiative:{YYYYMMDD}` | Bot (P2-10) | Initiative daily budget, same key as the gateway quota manager (`QuotaTarget.guild(gid, "shades_initiative")`), 48 h; capped by the intensity |
| `shades:staff:rate:{guild_id}:{hour}`, `shades:staff:topic:{guild_id}:{sha16}[:n]`, `shades:staff:mention:{guild_id}`, `shades:staff:msg:{message_id}` | Bot (`shades/staff_channel.py`, P2-10) | Staff channel: 4 messages / hour, topic grouping 30 min (+ folded count), role mention once per 6 h, the shade's staff message ids (7 days) |
| `guard:cache:{sha40}` | Gateway (`gateway/clients/guard.py`, P2-16) | Guardrail verdict by fingerprint of kind + text (JSON, no text), 6 h; a failed verdict is never cached |
| `shades:guard:hits:{guild_id}:{user_id}`, `shades:guard:pause:{guild_id}:{user_id}` | Bot (`shades/guardrails.py`, P2-16) | Detections of a member in the last hour (≥ 3 = stop); pause after a stopped conversation (10 min, active mode) |
| `shades:guard:obs:{YYYYMMDD}` (HASH), `shades:guard:fp` (LIST ≤ 500) | Bot (P2-16) | Observation counters `kind:attack` / `kind:total` / `kind:false_positive` (35 days); false positives marked by the team (report id, category, signals) for the evaluation |
| `shades:watch:count:{guild_id}:{signal}`, `shades:watch:breaker:{guild_id}`, `shades:watch:channel:{channel_id}` | Bot (`shades/watch.py`, P2-16) | Watcher counters per signal (window of the signal); per-server breaker (JSON signal + date, until the team re-enables, 30 days max); channel pause after a coordinated attack (1 h) |
| `shades:teamreport:{id}`, `shades:teamreport:dedup:{guild_id}:{user_id}:{category}`, `shades:teamreport:count:{guild_id}:{YYYYMMDD}` | Bot (`shades/reports.py`, P2-16) | Team reports (JSON, 30 days), dedup 6 h per member + category, 10 per server per day (the watcher's breaker cards exempt) |
| `shades:credits:{guild_id}:balance`, `:reserved`, `:account`, `:hold`, `:spent:d:{YYYYMMDD}`, `:spent:m:{YYYYMM}`, `:alert:{day\|month}:{period}:{pct}`, `:alert:low`, `:rebuild` | Bot (`shades/credits.py`, P2-19, only with `SHADES_CREDITS_ENABLED`) | Pay-as-you-go credits cache: balance (rebuilt from the append-only `shade_usage_ledger`, TTL 3 h refreshed hourly; missing = no paid turn), reservations of running turns (TTL 10 min), account snapshot (JSON, 3 h), hold after a failed ledger write (10 min), this day / month's debits (48 h / 33 days), one-shot alert markers (`SET NX`), rebuild throttle (60 s). Reserved and settled atomically by `RESERVE_LUA` / `SETTLE_LUA`. Never written by the backend (it publishes `shades_credits_topup` / `shades_credits_account` on `moddy:subscription:updates`, see SHADES_CREDITS.md) |
| `shades:q:{guild_id}:m:{user_id}:{period}`, `shades:q:{guild_id}:r:{role_id}:{period}`, `shades:q:{guild_id}:t:{period}`, `shades:q:{guild_id}:n:{user_id}:{period}` | Bot (`shades/quotas.py`, P2-17) | Server quotas: exchanges of a member / of a role's shared pool / of the whole server (the period's usage, read by `/config` and the dashboard), and the "limit reached" notice marker (`SET NX`). `{period}` = `YYYYMMDD` or `YYYYMMDDHH` in `member_quotas.timezone`; checked and incremented atomically by one Lua script (`RESERVE_LUA`), given back by `RELEASE_LUA`; TTL = until the reset + 60 s. Read-only for the dashboard |
| `shades:sheet_refusals:{user_id}` | Bot (`shades/custom/review.py`, P2-09) | Refused shade sheets / rules / avatars by a member, counter, TTL 24 h; 3+ = warning log |
| `moddy:ai_detector:trust_list` | Bot (`services/ai_detector_service.py`) | Official C2PA trust list (PEM), `SET EX 86400`; shared by every bot process, re-downloaded by whichever process finds it expired ([AI_DETECTOR.md](../features/AI_DETECTOR.md)) |

---

## 4. Adding a new Redis-based service

`services/feeds_client.py` is the reference implementation — copy its shape
for a new service rather than inventing a new transport style. Checklist:

1. **Own your namespace.** Prefix every stream/channel/key with the
   service's name (e.g. `myservice:commands`, `myservice:events`,
   `myservice:heartbeat`) — never reuse `moddy:*` (backend-owned) or
   `feeds:*` (feeds-owned).
2. **One client class**, constructed with `self.bot = bot` and a `redis`
   property that reads `getattr(self.bot, "redis", None)` (never assume the
   bot has connected — guard every call).
3. **Commands you send**: `XADD <service>:commands {"data": json.dumps({...,
   "request_id": uuid4()})}`, then await a future resolved by a background
   reader on `<service>:replies` matching `request_id`, with a timeout
   (`asyncio.wait_for`, return an `{"ok": False, "error": "timeout"}`-style
   dict rather than raising).
4. **Events you receive**: if delivery must never be missed, use a stream +
   consumer group (`XGROUP CREATE ... mkstream=True`, ignore `BUSYGROUP`),
   `XREADGROUP` in a loop, and always `XACK` after handling — even on
   failure — unless you have real retry/DLQ logic (the feeds queue design
   deliberately trades "never gets stuck" for "the service already dedups").
5. **Start/stop**: a `start(handler)` that spawns the reader/consumer as
   `asyncio.create_task`s, guarded by a `self._started` flag, and a `stop()`
   that cancels them — called from the bot's setup/shutdown, not from
   arbitrary cog code.
6. **Health**: publish a heartbeat key with a short TTL if other
   services/the backend need to know you're alive.
7. **Document the contract**: JSON payload shapes for every command/reply/
   event, add the streams/channels to the inventory tables above, and if the
   backend needs to interoperate, add a `docs/<FEATURE>.md` like
   `docs/features/SOCIAL_NOTIFICATIONS.md` §2 (bot ⇄ service contract) and §6
   (backend integration options).
8. Wire the client into the bot once (e.g. in `cogs/<feature>.py`, mirroring
   `cogs/social_notifications.py` owning `FeedsClient`) — don't instantiate
   ad-hoc Redis clients scattered across cogs/modules.

### Security contract for `moddy:tasks`

The backend is the only legitimate producer. It signs a canonical JSON object
built from `type`, `guild_id`, `payload`, `task_id` and `issued_at` with
HMAC-SHA256 and `TASK_STREAM_SECRET`. The bot rejects missing or malformed
signatures, stale timestamps, duplicate `task_id` values and deployments where
the secret is absent or shorter than 32 characters. Rotate this secret on both
services together. The exact wire format, canonicalization rules and deployment
order live in [TASK_SIGNATURE.md](TASK_SIGNATURE.md).

---

## 5. Naming conventions

- `moddy:*` — backend-owned, cross-cutting (Pub/Sub events, `moddy:tasks`,
  guild/session cache).
- `<service>:*` — a specific external service's own namespace (`feeds:*`,
  and whatever a new service picks).
- `notifications:queue` — the one exception grandfathered in from the feeds
  integration (not `feeds:notifications`); don't reuse it for anything else.
- `bot:*` — bot-only cache keys with no cross-service meaning (per
  `docs/integration/BACKEND-INTEGRATION.md` §9).
- `stats:*` — the statistics system's own keys ([STATS.md](../infra/STATS.md)). Counters
  do **not** live here: they are aggregated in the bot's memory and flushed
  straight to Postgres, so a Redis outage costs only the distinct-people
  counts.
- JSON payloads on Pub/Sub and Streams commonly carry a `type`/`action` field
  to dispatch on, and a `request_id` when a reply is expected. Discord IDs
  travel as strings in stream fields (`XADD` only accepts strings) — always
  `int()` them back on the read side.

---

## 6. See also

- [docs/integration/BACKEND-INTEGRATION.md](BACKEND-INTEGRATION.md) — full bot ⇄ backend
  contract (Pub/Sub event types, `moddy:tasks` task types, cache key TTLs).
- [docs/features/SOCIAL_NOTIFICATIONS.md](../features/SOCIAL_NOTIFICATIONS.md) §2, §6 — the
  concrete worked example of a service integration end to end (commands,
  replies, queue, backend delegation options).
- [docs/features/GLOBAL_SANCTIONS.md](../features/GLOBAL_SANCTIONS.md) — `moddy:sanctions`
  Pub/Sub payloads.
- [docs/features/ALTGUARD.md](../features/ALTGUARD.md) — `altguard:verdict` / `altguard:membership`
  payloads, and the two HTTP endpoints that complete that contract.
- `gateway/quota.py` — plain-key counter pattern for rate/quota tracking.
