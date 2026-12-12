# Session: Shades P1-04 — conversations and bounded context

**Date:** 2026-12-09
**Agent:** Claude Code (model actually used: **Opus 5.5** for the whole
session; the brief asked for Sonnet, which is not available in this
environment). The imposed Sonnet procedure (README §3 b) was followed: tasks
in brief order, tests after each, open choices recorded in PLAN §19.
**Brief:** [docs/features/shades/sessions/P1-04-conversations-contexte.md](../features/shades/sessions/P1-04-conversations-contexte.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

The code now knows, without AI, which conversation a message belongs to, when
a participant's attention ends, when a conversation falls asleep, resumes or
starts a new chapter, and builds a fixed-size context for a turn (verbatim
recent exchanges, rolling summary, channel preview, empty memory share),
whatever the conversation length or channel traffic. Everything lives in
Redis with an expiry. The service attaches every perceived message, takes the
per-conversation turn lock, waits the batching window, gathers pending
messages and logs the decision; it still answers nothing (P1-05).

## Changes Made

New:
- `shades/conversations.py` — settings, model, closers / stop detection, pure
  core (`decide`, `is_asleep`, `start_or_resume_in`, `apply_shade_message`,
  `record_entry`, `busy_transition`) and the Redis store (`attach`,
  `start_or_resume`, `record_shade_message`, `put_to_sleep`, `on_reaction`,
  `busy_state`, turn lock and pending list).
- `shades/context.py` — `ContextBudget`, `TIER_BUDGETS`, `budget_for`,
  `ContextChunk`, `ContextBundle`, `build_context`, `estimate_tokens`,
  `refresh_summary`.
- `shades/data/closers.json` — closing and stop phrases, fr / en / es / pt / de.
- Tests: `test_conversations_attach.py`, `test_conversations_lifecycle.py`,
  `test_busy_mode.py`, `test_context_budget.py`, `test_rolling_summary.py`,
  `test_lock.py`; `conftest.py` FakeRedis extended (sets, `SET NX PX`, `MGET`, …).

Modified:
- `services/shades_service.py` — `on_wake`, `on_message`, `on_reaction`,
  `run_turn` (lock + batching window + pending + debug decision).
- `cogs/shades.py` — non-waking stored messages spawn `on_message`; new
  `on_raw_reaction_add` (cache-only filters, ignores bots and Moddy).
- `tests/shades/test_cog_filters.py` — plain messages now also spawn
  `on_message`; reaction routing test.
- Docs: `CLAUDE.md` (tree), `docs/integration/REDIS_COMMUNICATION.md`,
  `docs/integration/SHADES_INTEGRATION.md`, `docs/features/shades/PLAN.md`
  (§1 tree, §4.6 "Ce qui est construit (P1-04)", §19 question 16), brief
  criteria, README table.

## Decisions & Rationale

- **Verbatim transcript in the conversation** (deviation from the brief's
  model, which only had message ids): the shade's own messages never enter the
  channel ring (P1-03 drops bot authors), so the conversation keeps its last 20
  entries (500 chars each) and a bounded fold queue. Size of one conversation
  JSON is bounded (~20 KB worst case).
- **Rule 1 detail**: a reply to the shade → `yes`; a reply to a participant's
  message → attached as conversation context with `addressed = "no"` and the
  author's attention cut (they talk to someone else), unless the message also
  calls the shade.
- **Closers** match on a short message only (≤ 6 words, no "?"), at the start
  or end, after removing the shade's names (and greeting words as a second
  try). **Stop requests** match only when they are the whole message
  (« stop », « moddy, tais-toi »), so « para mim… » is not a stop. All five
  languages are checked on every message (no language detection).
- **Stop (CR-08)**: the conversation is put to sleep, everyone's attention is
  cut and `silenced = True`; only a new explicit call (name, mention, reply)
  resumes it, which clears the flag. The stop message itself is `addressed = "no"`.
- **Busy mode**: max(current minute, previous minute) of the P1-03 rate
  counter, enter ≥ 20 / min, leave ≤ 12, flag `shades:busy:*` (180 s). Busy
  shortens attention to 30 s at check time (no rewrite), halves the preview
  share (max 3 messages) and keeps only participants' messages or replies to
  the conversation.
- **Chapters** keep the same conversation id (`chapter + 1`, `turn_count = 0`);
  the whole transcript moves to the fold queue so the next
  `refresh_summary(..., force=True)` makes the summary the starting point.
- **Lock before a conversation exists**: key `new:{channel_id}:{author_id}`.
  Release is get-then-delete with the owner token (a stale lock expires by
  itself after 60 s).
- **Token estimate**: chars / 4 for alphabetic scripts, 1 per CJK / kana /
  hangul character, +4 per chunk, ×1.1 margin. No dependency.
- **Every chunk is `trusted = False`** in part 1 (the shade's own words were
  produced from untrusted input); only a future `system_info` chunk is trusted.
- **Settings** from environment variables `SHADES_CONV_<FIELD>` only; the
  catalogue route of the brief is not wired (simplest option).

## Deviations from the plan / brief

- Transcript / fold queue / `silenced` added to the model (above).
- Extra Redis key `shades:busy:{channel_id}` (hysteresis state).
- Settings not overridable from the LLM catalogue (env only).
- Concurrent writes to the same conversation are last-writer-wins (no WATCH):
  two messages in the same conversation within a few ms can lose one
  participant update. Acceptable for part 1, noted for P1-05.

## Verified / not verified

- **Verified** (tests, injected clock, FakeRedis / simulated LLM): the four
  rules and their priority, several conversations per channel, threads,
  attention cuts (timeout, reply to another, mention of another, closers in
  5 languages, reaction, stop), sleep, resume < 1 h vs new, chapters by turns
  and age, busy threshold + hysteresis + effects, bundle bound for 0 / 10 /
  10 000 messages on every tier, provenance, summary folding / re-summary /
  provider failure, one turn at a time, pending grouped into one next turn,
  release on exception, Redis absent or failing.
- **Not verified**: nothing on Discord, a real Redis or a real `summary`
  model. The summary prompt was never run against a provider.

## Tests

- `tests/shades/`: 247 passed, 1 skipped (PostgreSQL opt-in); `tests/test_persistent_views.py` green.
- Full suite: 4808 passed, 2 skipped, **1 failed — pre-existing**
  (`tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`).

## Criteria (brief §7)

- [x] Attachment, attention, sleep, resume and chapters per §4.6, tests with
  injected clock — `test_conversations_attach.py`, `test_conversations_lifecycle.py`.
- [x] Fixed context size per tier, proven by test —
  `test_context_budget.py::test_bundle_is_bounded_whatever_the_input` (tiers 1–5 × 0 / 10 / 10 000).
- [x] All state in Redis with expiry, nothing in Python memory —
  `TestStore::test_attach_saves_and_expires`, `test_lock.py` (lock / pending TTL);
  the only module-level caches are the parsed settings and closers file.
- [x] `python3 -m pytest -q` green (except the pre-existing failure above).

## API exposée (for P1-05)

`shades/conversations.py` (`import shades.conversations as conv`):

- `ConversationSettings` (frozen; env `SHADES_CONV_<FIELD>`), `default_settings()`.
  Defaults: `attention_s=120`, `busy_attention_s=30`, `sleep_after_s=900`,
  `resume_within_s=3600`, `chapter_max_turns=30`, `chapter_max_age_s=7200`,
  `busy_enter_per_min=20`, `busy_exit_per_min=12`, `busy_ttl_s=180`,
  `max_conversations_per_channel=8`, `shade_ids_max=20`, `message_ids_max=60`,
  `transcript_max=20`, `entry_max_chars=500`, `fold_batch=6`, `fold_queue_max=18`,
  `summary_max_chars=1000`, `closer_max_words=6`, `lock_ms=60000`,
  `pending_max=20`, `batch_window_s=1.5`; `conversation_ttl_s` = 4560.
- `Attachment(conversation_id: str | None, addressed: "yes"|"maybe"|"no", reason: str, busy: bool)`.
  Reasons: `reply_shade`, `reply_participant`, `call`, `call_new`, `attentive`,
  `closer`, `stop`, `other_member`, `channel`, `no_redis`.
- `await conv.attach(redis, perceived, signal, *, now=None, bot_user_id, names, settings=None) -> Attachment`
  (never raises; Redis down → `no_redis`, `yes`/`maybe` from the signal).
- `await conv.start_or_resume(redis, *, guild_id, channel_id, participants, now=None, conversation_id=None) -> (Conversation, "live"|"resumed"|"new"|"chapter")`
  — call **right before sending**; on `"chapter"` (or `"resumed"`), run
  `refresh_summary(..., force=True)` then `save_conversation`.
- `await conv.record_shade_message(redis, *, channel_id, conversation_id, message_id, text, addressed_user_ids, now=None)`
  — after sending; renews attention of `addressed_user_ids`, `turn_count + 1`.
- `await conv.put_to_sleep(redis, *, channel_id, conversation_id, now=None)` —
  the shade has nothing to add.
- `await conv.get(redis, channel_id, conv_id)`, `await conv.save_conversation(redis, conv)`.
- `await conv.busy_state(redis, channel_id) -> BusyState(busy, rate)` with
  `.initiatives_allowed`, `.may_drop_stale_reply`.
- Turn lock: `async with conv.turn(redis, key) as held:`; `conv.turn_key(attachment, channel_id, author_id)`;
  `add_pending`, `take_pending`, `acquire_turn`, `release_turn`.
- `Conversation` fields: `id, guild_id, channel_id, chapter, participants: dict[int, Participant],
  shade_message_ids, message_ids, summary, turn_count, started_at, last_activity_at,
  asleep_at, transcript: list[TranscriptEntry], fold_queue, silenced`;
  `TranscriptEntry(message_id, author_id (0 = shade), kind "member"|"shade", text, at, origin_channel_id)`.

`shades/context.py`:

- `budget_for(tier, *, busy=False) -> ContextBudget` (`TIER_BUDGETS[1..5]`:
  recent / summary / preview / memory tokens 1800/300/400/300 … 300/100/0/0).
  Tier: `(await bot.gateway.llm.tier_state(guild_id)).tier`.
- `build_context(conversation | None, ring, budget, *, requester_id=None, busy=False) -> ContextBundle`;
  `ring` = `await shades.perception.recent(bot.redis, channel_id)`.
  `bundle.chunks` order: `summary`, `channel_preview`, then recent
  (`requester` / `member` / `shade`), each part chronological;
  `bundle.tokens` per part; `bundle.part(*sources)`.
- `ContextChunk(source, author_id, origin_channel_id, message_id, text, trusted=False, at=None)` —
  `source` ∈ `requester | member | shade | channel_preview | summary | memory | system_info`.
- `await refresh_summary(llm, conversation, *, settings=None, force=False, guild_id=None, correlation_id=None) -> bool`
  (role `summary`, English instructions, never raises; caller saves).

`services/shades_service.py`: `on_wake(bot, perceived, signal)`,
`on_message(bot, perceived)`, `on_reaction(bot, *, channel_id, message_id, user_id)`,
`run_turn(bot, perceived, attachment, *, signal=None)` — **P1-05 plugs the gate
(for `maybe`) and the generation into `run_turn`**, at the comment marking it.

Redis keys: `shades:conv:{channel}` (SET), `shades:conv:{channel}:{id}` (JSON
`"v": 1`), `shades:busy:{channel}`, `shades:lock:{key}`, `shades:pending:{key}`.

Pitfalls: the batching window sleeps inside the lock (1.5 s) — keep the turn's
own time budget under `lock_ms`; conversation writes are last-writer-wins.

## Known Issues / Follow-ups

- Pre-existing `test_translate_button` failure.
- P1-03 did not add a "10. Précisions" section to this brief (README §3 c);
  its session log's Handoff was used instead.
- PLAN §19 question 16 (durations and the three choices above) to validate.
