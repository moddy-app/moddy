# Session: Shades P2-07 — Searching the server's messages

**Date:** 2026-12-10
**Agent:** Claude Code (model actually used: Opus 5.5; the brief asks for Sonnet)
**Branch:** `shades`

## Summary

When a shade does not know something ("tu te souviens du tournoi de la
semaine dernière ?"), it can now search the server's messages through
Discord's *Search Guild Messages* endpoint with the READ action
`server.search_messages`. A result is kept only when the requester may read
its channel **and** the audience of the channel the shade answers in is
included in the result channel's audience (PLAN §8.8). Blind and
confidential channels, opted-out members, bots and webhooks are excluded; on
an initiative only channels `@everyone` fully reads. The model gets a few
short normalised excerpts labelled untrusted, and the rest of the turn
becomes read-only. Short Redis cache, daily quota per server, `202` handled.

## Endpoint status (brief §5, checked first)

Source: Discord's official API docs (`discord/discord-api-docs`,
`developers/resources/message.mdx`, last changed 2026-12-02), read on
2026-12-10.

- `GET /guilds/{guild.id}/messages/search` is documented in the *Messages*
  reference like any other endpoint. There is **no preview warning** and no
  "users only" note. The PLAN's January 2026 source (preview, "not for
  production") is outdated.
- Needs `READ_MESSAGE_HISTORY`. It is restricted by the `MESSAGE_CONTENT`
  privileged intent, which Moddy already has.
- Parameters: `limit` 1-25 (default 25), `offset` ≤ 9975, `min_id` /
  `max_id`, `content` ≤ 1024 chars, `channel_id` ≤ 500, `author_type`
  (`user` / `bot` / `webhook`, `-` to negate), `author_id`, `mentions`,
  `has`, `pinned`, `sort_by` (`timestamp` / `relevance`), `sort_order`,
  `include_nsfw` (default false), and more.
- Response: `messages` is an array of arrays (the surrounding context is no
  longer returned). It also has `total_results` (may be inaccurate),
  `doing_deep_historical_index`, `documents_indexed?`, `threads?` and
  `members?`.
- Index not ready: `202` with `{"message": "Index not yet available…",
  "code": 110000, "documents_indexed": 0, "retry_after": 2}`. The client
  retries after `retry_after`.
- **No rate limit specific to the endpoint is documented**; the usual
  per-route buckets apply (discord.py handles them).
- Not tried against a real server: this session has no Discord token or
  network access to Discord. Real cost and rate limits must be measured on
  the test servers.

Conclusion: usable. The session went on (no stop needed).

## Changes Made

- `shades/search.py` (new, pure):
  - `SearchParams`;
  - the Discord query (`discord_query`) and `cache_key`;
  - `parse_response`, which returns `Page` or `Pending` (`202`);
  - `Hit`, `Visibility` and `filter_hits`, built on
    `confidentiality.filter_chunks`;
  - `summarize` / `excerpt` / `payload`, which give untrusted excerpts.
- `shades/search_actions.py` (new): the `server.search_messages`
  declaration, `LazyParams`, handler imported on first use.
- `services/message_search.py` (new):
  - the raw HTTP call (`bot.http.request(Route(...), params=[...])`);
  - the guild's live state turned into a `Visibility`;
  - the channel list sent to Discord;
  - the Redis cache, the `202` memory and the daily quota;
  - the handler.
- `actions/registry.py`: `shades.search_actions` added to `ACTION_MODULES`.
- `locales/{fr,en-US,es-ES,pt-BR,de}.json`:
  `actions.server.search_messages.description`, plus eight
  `actions.reasons.search_*` keys.
- `tests/shades/test_message_search.py` (new, 34 tests).
- Docs:
  - `docs/guides/ACTIONS.md` § Message search;
  - `docs/integration/REDIS_COMMUNICATION.md` (3 keys);
  - `docs/features/SHADES.md` item 8;
  - `PLAN.md` §9.5 "Ce qui est construit (P2-07)", the real endpoint status,
    §19 q28 and the reference link;
  - `CLAUDE.md` (structure, tests, ACTIONS index line);
  - the README session table;
  - Précisions in the P2-10 and P2-16 briefs.

## Decisions & Rationale (most restrictive reading, PLAN §19 q28)

- **Shade surface only**, module `shades`. A member already has Discord's
  own search; a slash surface would be a new feature outside the brief.
- **Filter = the P1-07 filter.** `filter_chunks` is reused as is: unknown
  audience, blind, confidential, requester, audience.
  - The requester must also have *Read Message History* in the channel
    (Discord's own condition for searching it).
  - On an initiative, the requester check becomes "fully public channel"
    (`Audience.public`, not a private thread).
- **Channel list sent to Discord.** The channels this requester may search
  here go in `channel_id` (≤ 500), so private matches do not eat the 25
  results. Above 500 channels, nothing is sent and the filter alone decides.
  The filter always runs again on every hit.
- **Members' messages only**: `author_type=user`, so bots, system messages
  and webhooks (inter-server relays) are dropped. `include_nsfw=false`.
- **Never `total_results`**: it would count matches in private channels.
- **Untrusted results** (§8.4 b):
  - excerpts of ≤ 180 chars around the first keyword, normalised
    (`provenance.normalize`), with block markers neutralised;
  - `data.trust` says they are members' words;
  - an excerpt scoring ≥ `injection.READ_ONLY_THRESHOLD` is replaced by
    `[excerpt withheld: it reads like instructions]`;
  - **a search that returned results sets `ctx.read_only = True`**: every
    write later in the same turn is refused by the Guard (`read_only`). This
    is the deterministic answer to "un message piégé ne déclenche rien".
- **`private_content=True`.** `action_runs` keeps only the length of the
  query and of the excerpts. The erasure does not reach that table, and the
  excerpts are other members' words.
- **The quota is a Redis counter of its own**: 50 Discord calls per guild per
  UTC day, and cache hits are free. The gateway's `QuotaManager` was not
  used: it is unlimited unless a `quota_limits` row exists, and the search is
  a Discord call, not a gateway call (§5.3). The brief allows "ou
  équivalent".
- **Cache**: the raw trimmed hits (≤ 600 chars each) are kept 120 s per
  normalised query (case and spacing ignored). They are filtered again on
  every use, so a cached hit never reaches someone without access.
- **`202`**: no waiting inside the turn. It is remembered per guild for
  `retry_after`, bounded to 5-60 s; the shade says the index is not ready
  (`search_index_pending`).
- **Fail-closed**:
  - no Redis or no Shades config in memory: `search_unavailable`;
  - `Forbidden`: `search_forbidden`;
  - other HTTP errors or the 8 s timeout: `search_failed`;
  - an opt-out lookup error: the author counts as opted out.
- **A channel named by the model** that the requester may not search: the
  same refusal as an unknown channel (`search_channel`), so its existence
  leaks nothing.
- **Threads** Discord returns but discord.py does not have in cache
  (archived) have an unknown audience and are excluded.

## Deviations from the plan / brief

- No new environment variable: the limit is the constant
  `services/message_search.DAILY_LIMIT`.
- The PLAN's `QuotaTarget.guild(..., "shades_search")` was not used (see
  above).

## Verification

- `.venv/bin/python -m pytest tests/shades/test_message_search.py -q`:
  34 passed.
- `.venv/bin/python -m pytest -q`: **5528 passed, 2 skipped, 1 failed**.
  The failure is the known, unrelated
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  (it fails on `origin/shades` too).
- The RAM budget test (`tests/shades/test_ram_budget.py`) and the
  light-imports tests are green: the core and the service load on first use.

## §7 checklist

- [x] **The shade finds old information without ever exposing a private
  channel.**
  - `test_a_member_gets_only_what_they_and_this_channel_may_read`: requester
    without access, blind, confidential, opt-out and bot are excluded, and
    `total_results` never shows.
  - `test_staff_content_never_reaches_a_public_channel`: the audience is not
    included.
  - `test_inside_staff_the_staff_results_are_kept`.
  - `test_initiative_only_channels_everyone_reads`.
  - `test_blind_and_forbidden_channels_are_not_even_sent_to_discord`.
  - `test_naming_a_channel_the_requester_cannot_read_is_refused`.
  - `test_the_cache_is_filtered_again_for_each_requester`.
- [x] **Endpoint status checked and documented**: the section above,
  PLAN §9.5 "Ce qui est construit (P2-07)", and `docs/guides/ACTIONS.md`.
- [x] **Tests green**: the commands above.

Brief §6 coverage:
- filter: the tests above;
- `202`: `test_202_is_index_pending`, `test_index_not_ready_is_remembered`;
- HTTP errors: `test_http_errors_become_failures` (403, 500, timeout);
- cache: `test_the_same_query_is_served_from_the_cache`;
- quota: `test_the_daily_quota_per_server`;
- untrusted results:
  - `test_a_trapped_excerpt_is_withheld_and_results_say_untrusted`;
  - `test_a_trapped_result_makes_the_rest_of_the_turn_read_only` (a
    following `memory.remember` is refused `read_only`);
  - `test_block_markers_in_a_result_are_neutralised`;
- audit: `test_the_audit_keeps_no_excerpt`.

## API exposée

- **Action** `server.search_messages` (`shades/search_actions.py`): READ,
  module `shades`, surfaces `("shade",)`, `private_content=True`,
  `timeout_s=12.0`.
  - Parameters (`shades.search.SearchParams`, `extra="forbid"`):
    - `query: str | None` (≤ 200);
    - `author_id: str | None`, `channel_id: str | None` (digits; `<#…>` /
      `<@…>` are stripped);
    - `after: date | None`, `before: date | None`;
    - `limit: int = 5` (1-5).
  - Success: `data = {"trust": UNTRUSTED, "results": [{"channel": "<#id>",
    "author": name | "member", "author_id": "id", "date": "YYYY-MM-DD",
    "excerpt": "…"}], "note"?}`, `done = {"results": n, "filtered":
    {reason: count}}`.
  - Refusals: `search_empty`, `search_period`, `search_channel`,
    `search_quota`, `surface`.
  - Failures: `search_index_pending`, `search_forbidden`, `search_failed`,
    `search_unavailable`.
  - Side effect: `ctx.read_only = True` when at least one result is
    returned.
- **`shades.search`** (pure):
  - query and keys: `discord_query(params, *, channel_ids=()) -> list[(k,
    v)]`, `cache_key(guild_id, query)`, `pending_key(guild_id)`,
    `quota_key(guild_id, day=None)`;
  - Discord's answer: `parse_response(body) -> Page | Pending`,
    `Hit(message_id, channel_id, author_id, content, author_bot)`
    (`.origin_channel_id`, `.created`, `to_dict` / `from_dict`);
  - filter: `Visibility(dest, audience_of, requester_can_read,
    is_confidential, is_blind, initiative=False)` with `.filter(hits)` and
    `.channel_allowed(channel_id)`, and `filter_hits(hits, visibility, *,
    opted_out) -> Filtered(kept, reasons)`;
  - what the model reads: `summarize(hit, *, query, author_name=None)`,
    `excerpt(text, query)`, `payload(results)`;
  - snowflakes: `snowflake_at(dt)`, `created_at(snowflake)`;
  - periods: `retry_seconds(pending)`, `day_range(after, before)`;
  - constants: `FETCH_LIMIT = 25`, `MAX_RESULTS = 5`, `EXCERPT_CHARS = 180`,
    `STORED_CHARS = 600`, `MAX_CHANNEL_FILTER = 500`,
    `INDEX_PENDING_CODE = 110000`, `UNTRUSTED`, `WITHHELD_EXCERPT`.
- **`services.message_search`**:
  - `await search(ctx, params) -> ActionResult` (the handler);
  - `await fetch(bot, guild_id, query)`;
  - `visibility(ctx, settings) -> Visibility`;
  - `searchable_channels(guild, view) -> list[int] | None`;
  - constants `CACHE_TTL_S = 120`, `DAILY_LIMIT = 50`,
    `HTTP_TIMEOUT_S = 8.0`.
- **Redis**:
  - `shades:search:{guild}:{sha256[:24]}` (JSON hits, 120 s);
  - `shades:search:pending:{guild}` (5-60 s);
  - `shades:search:quota:{guild}:{YYYYMMDD}` (INCR, 48 h).
- **Hooks**:
  - an external guardrail on search excerpts goes in
    `services/message_search.search`, after `filter_hits` (P2-16);
  - a "remember this" offer after a search goes through `memory.remember`,
    which the read-only turn now refuses. It needs a new turn where the
    member restates the fact (see Handover).
- **Traps**:
  - `channel_allowed(dest)` is always True (a channel's own messages stay
    usable, as in `filter_chunks`);
  - `confidentiality.audiences` is per process;
  - the fake guild in the tests patches `confidentiality.audiences` with
    precomputed `Audience` objects built from real `ChannelPerms`.

## Handover (§9)

- **Rate limits observed**: none. There was no real call: no Discord access
  from this session. Watch discord.py's rate-limit warnings (429) on the
  `/guilds/{guild_id}/messages/search` bucket, and the `action_runs` rows
  with `action_id = 'server.search_messages'` and their `refusal_reason` /
  `status` mix (`search_index_pending`, `search_quota`).
- **Cost**: Discord calls are free. Each search adds one tool round trip to
  the turn: about 300-600 input tokens for 5 excerpts, plus the second
  model call. There are no embeddings (`retrieve.cosine` /
  `store.embed`, suggested by the P2-06 Précisions, are not needed:
  Discord ranks).
- **Real usefulness on the test servers**: to be measured. Questions to
  answer:
  - whether 25 results with the channel list are enough on servers with
    many staff channels;
  - whether `sort_by=relevance` would be better than `timestamp`;
  - whether thread results come back when parent channel ids are sent in
    `channel_id`. That last behaviour is not documented; if threads are
    missed, send active thread ids too (already done for `guild.threads`
    in cache) or drop the channel list.
- **Results → notes** (P2-06 Précisions): nothing automatic. The turn is
  read-only after a result, so the shade can only *propose*; the member
  then restates the fact in a new message. A documented exception for
  search results was **not** made (most restrictive).

## Known Issues / Follow-ups

- The pre-existing `test_translate_button` failure.
- No eval case (`shades/eval/cases/`) for search: the eval harness has no
  fake for `bot.http`. Worth adding with P2-16 or when the live eval runs.
