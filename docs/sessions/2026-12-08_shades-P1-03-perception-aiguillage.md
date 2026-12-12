# Session: Shades P1-03 — perception and routing

**Date:** 2026-12-08
**Agent:** Claude Code (model actually used: **Opus 5.5** for the whole
session; the brief asked for Sonnet. Sonnet sub-agents are not available in
this environment, as in P1-02)
**Brief:** [docs/features/shades/sessions/P1-03-perception-aiguillage.md](../features/shades/sessions/P1-03-perception-aiguillage.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

On a test server where Shades is active / in simulation, every guild message
goes through a cheap filter chain (`cogs/shades.py`), is turned into a small
`PerceivedMessage` and pushed to a per-channel Redis ring buffer (50 entries);
a message that calls the shade (mention, reply to Moddy, name) produces a
`WakeSignal` and spawns `services.shades_service.on_wake`, which only logs for
now. Staff commands share one routing function with the shade. No
conversation, no LLM call.

## Changes Made

New:
- `staff/framework/routing.py` — `Route`, `claims_message`, `is_staff` (60 s
  cache), `command_exists`, `shade_listening`.
- `shades/perception.py` — `PerceivedMessage`, cleaning, `channel_kind`,
  `perceive`, ring buffer (`push`, `update`, `remove`, `recent`) and rate
  counter (`rate`).
- `shades/wake.py` — `detect(msg, names, bot_user_id) -> WakeSignal | None`.
- `shades/privacy.py` (`is_opted_out`), `shades/blocks.py` (`is_blocked`,
  `is_guild_suspended`) — hooks returning False (P1-07 / P1-06 back them).
- `services/shades_service.py` — `on_wake(bot, perceived, signal)`.
- `cogs/shades.py` — `ShadesListener` (messages, raw edits, raw deletes).
- Tests: `tests/shades/conftest.py` (FakeRedis, BrokenRedis),
  `test_staff_routing.py`, `test_perception.py`, `test_wake.py`,
  `test_cog_filters.py`, `test_modules_ignore_shade.py`.

Modified:
- `modules/shades.py` — `cached_settings(bot, guild_id)` (memory only, never
  the DB) and `cache_is_cold`.
- `staff/framework/cog.py`, `staff/support_commands.py`,
  `staff/communication_commands.py` — return when `claims_message` is
  `SHADE`; the legacy cogs declare `LEGACY_COMMAND_TYPE` / `LEGACY_COMMANDS`.
- `modules/starboard.py` — never stars Moddy's own messages.
- `cogs/brocoli_chat.py` — in-memory set of known Brocoli channels +
  `is_known_brocoli_channel()` (filled on `/brocoli`, on each Brocoli message,
  and at `on_ready` for `BROCOLI_GUILD_IDS`).
- Docs: `CLAUDE.md` (tree), `docs/guides/STAFF_COMMANDS_FRAMEWORK.md`
  (*Routing with Shades*), `docs/guides/STAFF_SYSTEM.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/integration/SHADES_INTEGRATION.md`,
  `docs/features/shades/PLAN.md` (§4.1 ter "Ce qui est construit (P1-03)"),
  brief criteria, README table.

## Decisions & Rationale

- **Shades not listening → `STAFF`, no lookup.** Any staff-syntax message is
  handed to the staff system exactly as before (including "You are not a
  staff member"). The staff lookup happens only for staff-syntax messages in
  a guild where the shade listens.
- **"Is staff"** = super admin, developer or `TEAM` attribute — the criterion
  `check_command_permission` already applies. PLAN §4.1 bis said "has a role
  in the staff permission system"; the `TEAM` attribute is what that system
  checks. Cached 60 s (1024 entries); a DB error or no DB counts as staff and
  is not cached (the staff system answers, as today).
- **Unknown command** (`STAFF_UNKNOWN`): the dispatchers keep their own
  "unknown command" reply; the route only tells the shade to stay away.
- **No SQL per message**: the listener reads `cached_settings` (module manager
  memory). A cold cache answers None and warms the guild in the background
  (`bot.spawn`); that one message is missed. Opt-out / block / suspension are
  in-memory hooks until P1-06 / P1-07.
- **Filter order**: availability/DM → module state → bot/webhook author →
  routing → ignored/blind channel (thread → parent) or Brocoli channel →
  channel type → opt-out (nothing stored) → perceive + push → blocked /
  suspended (stored, never woken) → wake detection.
- **Redis down**: nothing raises (1 s timeout per call), nothing is stored,
  and the current message is still given to `on_wake` — P1-04 decides what to
  do without context.
- **`mentions_bot`** also counts a mention of the bot's managed role (what
  Discord's autocomplete often inserts for "@Moddy").
- **Wake strength**: mention / reply / name first, after a greeting word, or
  set off by a comma → `strong`; name elsewhere → `ambiguous` (P1-05's gate
  decides). Typos (one edit, incl. transposition) only for single-word names
  of ≥ 5 letters, with an exclusion list (moody, muddy, noddy, modo, mode…).
  Homoglyphs (Cyrillic "о") are not folded: P1-06's normalisation.
- **Edits / deletions** (`on_raw_message_edit` / `on_raw_message_delete`):
  an entry is replaced or removed only if it is still in the ring; an edit
  never adds a message that was never perceived.
- **Modules ignore Moddy**: every `on_message` listener already drops bot
  authors or Moddy itself (checked by a test over `cogs/` and `staff/`). The
  only module that reacted to Moddy was the starboard (reaction path) —
  fixed. Server logs of edits / deletions of Moddy's messages are kept on
  purpose (moderators audit what the bot said).

## Deviations from the plan / brief

- "Is staff" criterion (see above), recorded in PLAN §4.1 ter.
- `tests/shades/test_routing.py` named `test_staff_routing.py`: pytest
  collects by basename and `tests/automod/test_routing.py` exists.

## Verified / not verified

- **Verified** (tests on fakes): the 4 routing rows, mini-bot mention,
  non-regression of the three dispatchers, 10 000 messages → 50 in the ring,
  edit / delete, Redis absent or failing, filter order with a database that
  fails the test when touched, hooks called, wake cases and false positives.
- **Not verified**: nothing run on Discord or a real Redis (`LPUSH` / `LTRIM`
  / `LSET` / `LREM` semantics simulated by `FakeRedis`). The managed-role
  mention and `payload.message` on raw edits follow the discord.py 2.7 API but
  were not tried live.

## Tests

- `tests/shades/`: all green (83 new tests this session).
- Full suite: 4717 passed, 2 skipped, **1 failed — pre-existing**, unrelated
  (`tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  also failing on `main`).

## Known Issues / Follow-ups

- Pre-existing `test_translate_button` failure.
- A guild whose module cache is cold misses its first message(s) until the
  background load finishes.
- Brocoli channel created by `/brocoli` in a guild outside
  `BROCOLI_GUILD_IDS` is impossible today (command registered only there), so
  the startup warm-up covers every case.

## Handoff (P1-04)

- **Entry point**: `services/shades_service.py::on_wake(bot, perceived, signal)`
  — runs in `bot.spawn`, replace its body. `perceived` is the current message
  (already in the ring unless Redis is down).
- **Ring entry** (`shades:buf:{channel_id}`, newest first, ≤ 50, TTL 6 h),
  compact JSON:
  `{"message_id":int,"channel_id":int,"guild_id":int,"author_id":int,
  "author_name":str(≤32),"content":str(≤1500, NFKC, invisible chars removed),
  "created_at":epoch_ms,"channel_kind":"text|news|thread|forum_post|voice|stage",
  "thread_parent_id":int|null,"reply_to_id":int|null,"reply_to_author_id":int|null,
  "mentions_bot":bool,"mentions_users":[int],"has_image":bool,"has_voice":bool,
  "has_attachment":bool,"v":1}`.
  Read it with `await shades.perception.recent(bot.redis, channel_id, limit)`
  → `List[PerceivedMessage]`.
- **Rate**: `shades:rate:{channel_id}:{epoch_minute}` (INCR, TTL 120 s);
  `await shades.perception.rate(bot.redis, channel_id[, minute])`.
- **WakeSignal**: `kind` ∈ `mention | reply | name`, `strength` ∈
  `strong | ambiguous`, `matched` = the name (kind `name`).
- **Settings**: `modules.shades.cached_settings(bot, guild_id)`; simulation vs
  active via the module instance (`is_simulation`).
- **Hooks to back**: `shades.privacy.is_opted_out` (P1-07),
  `shades.blocks.is_blocked` / `is_guild_suspended` (P1-06). Keep them
  memory/Redis only — they run per message.
- **Invalidation**: `ShadesModule.invalidate_caches()` is still a no-op; the
  ring does not depend on config, so nothing was hooked there.
