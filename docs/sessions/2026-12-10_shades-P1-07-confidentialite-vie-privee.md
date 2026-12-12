# Session: Shades P1-07 — confidentiality and privacy

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5**. The brief asks for Sonnet; the session
ran on the model the user had selected. The imposed Sonnet workflow (§3 b of
the README: one task per brief point, tests after each) was followed. No
sub-agents were used.
**Brief:** [docs/features/shades/sessions/P1-07-confidentialite-vie-privee.md](../features/shades/sessions/P1-07-confidentialite-vie-privee.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

What is said in a channel now stays with its audience:
- Before the prompt, every context chunk whose origin does not include the
  destination channel's readers is removed. So are chunks from a confidential
  or blind channel, and chunks the requester cannot see.
- When context was withheld, the model may answer `[private]`. The shade then
  answers the requester alone, in a DM sent through `bot.notifications`.
  In the channel it only says that it answered privately.

A member can stop being read, on one server or everywhere:
- They are dropped from the rings and conversations at once.
- They can also erase what Shades knows of them, confirmed by a button only
  they can click.
- Both are in `/preferences` → Shades.

An hourly loop deletes expired turns, flagged turns past 30 days and expired
attempts. `/config` warns about "staff" channels that `@everyone` can read.

## Changes Made

New:
- `shades/confidentiality.py`:
  - `ChannelPerms`, `Overwrite`, `Audience`, `audience()`;
  - `is_included`, `result_visible_in`, `filter_chunks` → `FilterResult`;
  - `snapshot(channel)`, `member_can_view`, `AudienceCache`, `audiences`;
  - `looks_like_staff`, `staff_channels_visible_to_everyone`.
- `shades/data/staff_channel_names.json`: words in 5 languages.
- `shades/retention.py`: `sweep(repo) -> SweepResult`,
  `turn_retention_days()`, `flagged_retention_days()`.
- `utils/shades_privacy_views.py`: `ShadesReadSelect`, `ShadesEraseButton`,
  `add_shades_page`, `add_erase_confirmation`, `apply_choice`.
- New tests:

  | File | Tests |
  |---|---|
  | `test_confidentiality.py` | 24 |
  | `test_context_confidentiality.py` | 10 |
  | `test_privacy.py` | 16 |
  | `test_retention.py` | 6 |

Rewritten:
- `shades/privacy.py`:
  - `is_opted_out` (Redis SETs, warm-up after a flush, memory fallback);
  - `opt_out`, `opt_in`, `scopes`, `warm_cache`;
  - `erase_my_data`, `register_eraser` / `ERASERS`.

Modified:
- `services/shades_service.py`:
  - `_filter_context` runs before the prompt;
  - `_private_reply` and `_dm_target`;
  - `_authors`: every author whose words reached the prompt goes into
    `participants`;
  - `_flag`: turns with a `serious` / `severe` attempt are flagged;
  - retention comes from `shades.retention`.
- `shades/brain.py`: `TurnInput.private_allowed`, outcome `private`.
- `shades/prompt.py`: `PRIVATE_MARKER`, `PRIVATE_NOTE`, `PRIVATE_DM_NOTE`,
  `is_private`.
- `shades/perception.py`:
  - `guild_rings_key` (SET `shades:bufs:{guild}`, filled on push);
  - `ring_channels`, `remove_author`.
- `shades/conversations.py`: `forget_user`, `forget_user_in_channel`.
- `db/repositories/shades.py`:
  - new methods: `delete_stale_flagged_turns`, `delete_user_turns`,
    `delete_expired_attempts`, `delete_user_attempts`, `all_opt_outs`;
  - outcome `private`.
- `cogs/shades.py`:
  - invalidation listeners (channel, role, guild, thread, thread member);
  - `retention_loop` (hourly, guarded, started in `cog_load`).
- `cogs/preferences.py`:
  - a "Shades" button on the home page, shown while `SHADES_ENABLED`;
  - the `shades` and `shades_erase` pages;
  - `PreferencesView.build`;
  - the dynamic items are registered.
- `modules/configs/shades_config.py`: staff-channel warning, at most 5
  `<#id>` plus a count.
- `notifications/models.py`: the `shades` service.
- `automod/cache.py`: `LruTtlCache.discard`.
- `locales/*.json` (5):
  - `shades.voice.private_*`, `shades.private.*`;
  - `notifications.services.shades`;
  - `modules.shades.config.staff_warning*`;
  - `commands.preferences.buttons.shades`, `commands.preferences.shades.*`.
- Tests:
  - `tests/shades/conftest.py` (`sismember`);
  - `shade_fakes.py`: privacy and retention methods; removal by identity;
    the opt-out marker;
  - `test_cog_filters.py`: the opt-out marker.
- Docs:
  - `CLAUDE.md`;
  - `DATABASE.md`, `SHADES_INTEGRATION.md`, `REDIS_COMMUNICATION.md`,
    `RAILWAY.md`, `NOTIFICATIONS.md`;
  - `PLAN.md` §8.8, §9.6, §9.7, §19 q19;
  - the P1-07 brief (§7 ticked), the P1-08 brief (§11 Précisions), the P1-09
    brief (§10 Précisions);
  - the README table;
  - the P1-06 log: "API exposée" section added (now required by README §3 c).

## Decisions & Rationale

- **An audience is a set of rules, not a member list.**
  - It keeps an upper bound of the readers (grants) and a lower bound
    (guaranteed keys), both taken from Discord's own algorithm.
  - Inclusion is proven only when every grant of the destination is
    guaranteed at the origin. Any doubt answers "not included".
  - A test compares it with a small Discord permission simulator: 400 random
    pairs of channels and every member role set. It never allows a reader
    Discord would refuse.
- **Threads:**
  - Readers of a thread read its parent, so parent → thread is allowed.
  - A public thread has its parent's audience.
  - Nothing said in a private thread is used elsewhere: its members are not
    reliably known.
- **The audience cache is in process memory, not Redis** (as the brief says).
  `shades:aud:*`, listed in the brief's doc section, therefore does not exist.
  Role and channel events drop the whole guild's entries, which is simpler and
  safe because those events are rare.
- **Requester access is Discord's own answer**: `channel.permissions_for(member)`,
  plus membership for a private thread. If the member is not in the cache,
  they have no access.
- **Config not in memory during a turn** → every other channel is treated as
  confidential. The channel's own messages stay usable.
- **Private answer:** the turn is run again for the DM, with the context
  filtered for the requester only. Confidential and blind channels are still
  excluded. The DM goes through `bot.notifications` with
  `service_guild("shades", guild_id)` and author `MODDY`, and the answer is
  passed as a `{answer}` variable.
  In the channel the shade says one of three phrases:
  - `private_sent`: it answered in private;
  - `private_closed`: the member's DMs are closed;
  - `private_failed`: the DM failed for another reason.
- **Opt-out hot path:**
  - Redis SETs, no SQL.
  - Redis up but cold: one DB query per member per minute (memory LRU), and
    a database error means the member counts as opted out.
  - Redis down: memory only, no query.
- **Opt-out removes the member's live state**: ring entries and conversation
  entries. Conversations hold participants and summaries, so they are context
  too. A conversation they were alone in is deleted. Otherwise their entries
  and the rolling summary are removed.
- **Erasure deletes whole turns, never rewrites them.** A rewritten compressed
  prompt could keep a trace of the member, and a few days of debugging data
  are not worth that risk.
  - A turn is found by `requester_id` or `participants`, which now holds every
    author whose words reached the prompt.
  - Kept: active blocks and `severe` attempts, plus the count of automatic
    blocks already posed (`shades:abuse:blocks`).
  - Deleted: other attempts, and the short-lived counters (injections, last
    request, weary).
- **Flagged turns** now also include turns with a `serious` / `severe`
  attempt (the plan's list). They are kept up to `SHADES_FLAGGED_RETENTION_DAYS`
  (30).
- **`/preferences` → Shades shows while `SHADES_ENABLED` is on**, in every
  context including DMs: a privacy right should be reachable. The "not on this
  server" option only appears on a server where Shades runs.

## Deviations from the plan / brief

- **Redis down:** the brief asks for a memory cache with DB loading. Here, the
  DB loads only when Redis is up but cold. With Redis down, the memory cache
  alone answers. This keeps the existing "no SQL on the hot path" test intact,
  and nothing can be stored or answered without Redis anyway.
- `shades:aud:*` is not created (the cache is in memory, as §5.1 says).
- The brief's template was `confirm|cancel`. It is now `ask|confirm|cancel`:
  `ask` opens the confirmation page, and the same owner check runs on each.
- The `/config` channel descriptions already explain the effect (P1-02); only
  the staff warning was added.

## Verified / not verified

**Verified** by tests, with Discord, LLM, Redis and DB simulated:
- Audiences:
  - the plan's example (`#staff` → `#général` refused);
  - roles, member overwrites, admins, `@everyone` denied then a role allowed;
  - role denies, threads, unknown or other-guild channels;
  - the brute-force check against a Discord permission simulator;
  - the cache and its invalidation by cog events.
- Context filter:
  - a withheld chunk never reaches the prompt;
  - confidential and blind channels, requester access, chunks with no origin.
- Private answer:
  - goes through `send_dm` with a `shades` / `service_guild` source;
  - nothing leaks in the channel;
  - closed DMs are handled;
  - a confidential origin is not sent privately either;
  - the `[private]` marker is ignored when nothing was withheld.
- Opt-out:
  - per server and global;
  - rings and conversations cleaned;
  - the perception returns `opted_out` and stores nothing;
  - the cache is rebuilt after a flush, with one DB query per member;
  - DB error → opted out; Redis down → no SQL; opt-in.
- Erasure:
  - turns deleted, severe attempts and blocks kept;
  - the extension point works;
  - only the owner can click;
  - the ask → confirm flow.
- Retention:
  - expired, flagged and attempt sweeps;
  - bounded batches;
  - one failing step does not stop the others;
  - the loop body never raises;
  - serious attempts flag their turn.
- `/config` warning and persistent views.

**Not verified:**
- nothing on a real Discord server: real overwrites, the `discord.Object`
  keys of uncached members, thread member events;
- the real PostgreSQL queries (`participants @> ARRAY[$1]`,
  `make_interval(secs => …)`, `level = ANY($2::text[])`): the repository's
  real-database test needs `SHADES_TEST_DATABASE_URL`;
- the DM rendering through the real notification service.

## Tests

- `tests/shades/`: 56 new tests, all green.
- Full suite: **5033 passed, 2 skipped, 1 failed**. The failure was already
  there before this session and was not touched:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- `tests/test_persistent_views.py`: green.

## Criteria (brief §7)

- [x] No information can go from a channel to a channel whose audience is not
  included; when in doubt, it is blocked:
  - `test_confidentiality.py` (plan cases, `test_never_more_permissive_than_discord_on_random_setups`);
  - `test_context_confidentiality.py::test_withheld_context_never_reaches_the_prompt`.
- [x] Private answers go only through notifications:
  `test_context_confidentiality.py::test_private_answer_goes_through_notifications`
  (the member object has no usable `.send`).
- [x] Opt-out takes effect at once, everywhere the shade reads; erasure is
  confirmed by the member alone:
  - `test_privacy.py::test_opt_out_removes_the_member_from_rings_and_conversations`;
  - `::test_perception_ignores_an_opted_out_member`;
  - `::test_only_the_owner_can_click`.
- [x] Expired turns disappear automatically, and flagged ones are kept for
  the planned time: `test_retention.py`.
- [x] `pytest` and `tests/test_persistent_views.py` green (except the
  pre-existing failure).

## API exposée

- `shades/confidentiality.py`:
  - `audiences.get(channel) -> Audience`, `audience(ChannelPerms) -> Audience | None`;
  - `is_included(dest, origin) -> bool`;
  - `result_visible_in(dest: Audience | None, sensitivity: str | None) -> bool`;
  - `filter_chunks(chunks, *, dest, audience_of, requester_can_view, is_confidential, is_blind, private=False) -> FilterResult(kept, withheld, reasons)`;
  - `member_can_view(channel, member) -> bool`;
  - `audiences.invalidate_channel(id)` / `invalidate_guild(id)`;
  - `staff_channels_visible_to_everyone(channels) -> list[int]`.
- `shades/privacy.py`:
  - `is_opted_out(user_id, guild_id, *, bot) -> bool`;
  - `opt_out(bot, user_id, scope) -> PrivacyResult`, `opt_in(...)`;
  - `scopes(bot, user_id) -> set[int] | None` (0 = everywhere);
  - `erase_my_data(bot, user_id) -> EraseResult`;
  - `register_eraser(name, async fn(bot, user_id) -> dict)`;
  - `warm_cache(bot)`;
  - `GLOBAL = "global"`.
- `shades/retention.py`: `sweep(repo) -> SweepResult`.
- Prompt and brain: `PRIVATE_MARKER = "[private]"`, `PRIVATE_NOTE`,
  `PRIVATE_DM_NOTE`, `TurnInput.private_allowed`, outcome `"private"`.
- Service: `_filter_context(bot, guild, channel, perceived, chunks, *, private=False)`,
  `_private_reply(...)`.
- Perception and conversations:
  - `perception.ring_channels(redis, guild_id)`;
  - `perception.remove_author(redis, channel_id, author_id)`;
  - `conversations.forget_user(conv, uid)`;
  - `conversations.forget_user_in_channel(redis, channel_id, uid)`.
- Repository:
  - `delete_user_turns(user_id, limit)`;
  - `delete_user_attempts(user_id, *, keep_levels, limit)`;
  - `delete_stale_flagged_turns(max_age_days, limit)`;
  - `delete_expired_attempts(limit)`;
  - `all_opt_outs()`.
- Redis: `shades:optout:global`, `shades:optout:{guild_id}` (SETs),
  `shades:optout:loaded|loading`, `shades:bufs:{guild_id}`.
- Settings: `SHADES_TURN_RETENTION_DAYS` (5), `SHADES_FLAGGED_RETENTION_DAYS` (30).
- Custom ids:
  - `moddy:pref:manage:shades:<owner>`;
  - `moddy:pref:shades:read:<owner>:<guild>`;
  - `moddy:shades:erase:<owner>:ask|confirm|cancel`.
- Traps:
  - `participants` now means "authors whose words reached the prompt";
  - the audience cache is per process, so a mini-bot process has its own.

## To review (team)

- Legal review: keeping active blocks and severe attempts after an erasure.
- The PLAN §19 q19 choices.
- The list of "staff" words (`shades/data/staff_channel_names.json`).
- The wording of the `/preferences` → Shades page and of the private-answer
  phrases.

## Handoff

- **P1-08**: see its brief, §11 Précisions. It covers:
  - `privacy.opt_out` / `erase_my_data` as native actions, with button
    confirmation for erasure;
  - `result_visible_in`;
  - the `[private]` path.
- **P1-09**: see its brief, §10 Précisions. It covers:
  - excluding opted-out members from telemetry with `is_opted_out`;
  - `register_eraser` for any stored telemetry;
  - the new `participants`, `outcome` and `verdicts` contents.
- **P2-06 / P2-20**: register erasers. Memory notes must recompute the origin
  audience at use time (`audiences.get(channel)` + `is_included`).

## Known Issues / Follow-ups

- The pre-existing `test_translate_button` failure.
- The private answer costs a second model call. It only happens when
  context was withheld, which in part 1 almost never happens: context comes
  from the current channel.
