# Session: Shades P2-06 — structured memory

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (the brief asks for Sonnet; this side
session ran on Opus), started from the session that runs the Shades sessions
in order. No sub-agents.
**Brief:** [docs/features/shades/sessions/P2-06-memoire.md](../features/shades/sessions/P2-06-memoire.md)
**Branch:** `shades`

## Summary

PLAN §9: a shade remembers short, **typed** notes, never free text.

- **Levels**: member (preferences, facts they shared about themselves,
  relation with the shade, style), server (written when an admin asks:
  Manage Server), channel (Manage Channels, 14 days). The `shade` level is in
  the schema but neither written nor recalled (P2-09).
- **Writes** go through one action, `memory.remember`: the model proposes a
  note, `shades/memory/schema.py::validate` decides. A member note is always
  about the **requester** (no subject parameter), so "retiens que X est un
  voleur" is refused (accusation / another member's name / mention). Refused
  too: sensitive data (GDPR special categories, bank, credentials), personal
  data (e-mail, phone, IBAN, card), links, anything that reads like an order
  to the shade (flagged as a manipulation). Then server switches, blind
  channels, opt-out, moderation (**fail-closed**), per-subject caps, upsert.
- **Extraction when a conversation falls asleep**: one grouped JSON call per
  conversation (role `memory_extract`), at most 5 proposals, each written
  through `memory.remember` on the `system` surface (same rules, same audit).
  The model cites a line; the code takes that line's author as the subject;
  a value found only in someone else's lines is refused.
- **Recall**: one bounded query (200 candidates), scopes **recomputed at
  use**, the local confidentiality filter of the turn, one note per key, 8
  notes at most (similarity only when there are more), within the
  `memory_tokens` share of the context. Only the requester's notes, never
  another participant's (RL-05). Rendered in layer 4 as a `MEMORY` block of
  neutral facts, wrapped by the provenance delimiters.
- **Scopes** (`/preferences` → Shades): `origin_guild` / `same_shade`
  (default) / `all_shades`; the origin server caps it (`memory.export_cap`);
  a note born outside a public channel never leaves its server, and the
  origin channel must **still** be public (and not blind / confidential).
- **Member side**: `/shades memory` — list (pages of 8), delete one, wipe
  this server's or everything (confirmed), JSON export (RGPD access right).
  Erasure (`/preferences` → erase my Shades data) now includes the notes,
  the scope, and the member's name on server notes they wrote.
- **Admin side**: `/config` → Shades → **Memory** — server / channel notes
  on or off, the export cap, the last server / channel notes, delete one,
  purge each level (confirmed). Members' own notes are never shown there.
- **Nightly consolidation** (04:10 UTC): expired notes, caps, missing
  embeddings (≤ 500 a night). No LLM call.
- **Departures**: a member who leaves keeps their notes of that server 30
  days (back to 180 when they return).

## Files

**New**
- `shades/memory/__init__.py`, `schema.py`, `scopes.py`, `retrieve.py`
  (pure), `store.py`, `actions.py` (declarations), `handlers.py`,
  `params.py` (`LazyParams`), `extract.py`.
- `shades/data/memory_rules.json` — sensitive / accusation / instruction
  terms (fr, en, es, pt, de).
- `db/repositories/shade_memories.py` — `ShadeMemoriesRepository`
  (`bot.db.memories`).
- `utils/shades_memory_views.py` — `/shades memory` panel (`MemoryView`,
  `MemoryButton`, `MemoryDeleteSelect`, `ExportView`).
- `modules/configs/shades_memory_config.py` — `/config` → Shades → Memory
  (`ShadesMemoryView`, `MemoryOptionSelect`, `MemoryNoteSelect`,
  `MemoryPurgeButton`).
- `shades/eval/memdb_memory.py` (`FakeMemoriesRepo`),
  `shades/eval/memredis_zset.py` (sorted-set fakes, bound lazily),
  `shades/eval/cases/memory.jsonl` (7 scripted cases).
- `tests/shades/test_memory.py` (51 tests).

**Changed**
- `db/base.py` — tables `shade_memories`, `shade_memory_scopes` + indexes;
  `bot.db.memories`.
- `shades/config.py` — `memory` key (`ShadesMemory`: `guild`, `channel`,
  `export_cap`), error `invalid_memory`.
- `services/shades_service.py` — recall before the prompt (`_recall_memory`,
  `tooling_state.names`), extraction scheduled after a reply / a silence
  close.
- `shades/prompt.py` (`MEMORY` block), `shades/context.py` (comments),
  `shades/native_actions.py` (`TurnState.names`), `shades/privacy.py`
  (`memory` eraser).
- `actions/registry.py` (`ACTION_MODULES` + `shades.memory.actions`).
- `gateway/llm/catalog.json` + `catalog.py` — role `memory_extract`.
- `cogs/shades.py` — extraction loop (every minute), nightly consolidation,
  `on_raw_member_remove` / `on_member_join`.
- `cogs/shades_commands.py` — `/shades memory`; the group lost its
  `default_permissions` (see decisions).
- `cogs/preferences.py`, `utils/shades_privacy_views.py` — memory scope
  select (`ShadesMemoryScopeSelect`).
- `modules/configs/shades_config.py` — Memory button, `memory` merged on
  save.
- `utils/persistent_views.py` — `ShadesMemoryView`, `MemoryView`.
- `shades/eval/harness.py`, `run.py`, `memdb.py`, `memredis.py`,
  `README.md` — `setup.memories`, `prompt_contains`, lazy fakes (RAM budget).
- `locales/*.json` (5 locales) and `locales/commands/*.json` (32 files).
- Tests: `tests/shades/test_config.py`, `test_shades_commands.py`,
  `tests/test_persistent_views.py` (the new dynamic items).
- Docs: `CLAUDE.md`, `docs/infra/DATABASE.md`, `docs/infra/API_GATEWAY.md`,
  `docs/integration/SHADES_INTEGRATION.md`,
  `docs/integration/REDIS_COMMUNICATION.md`, `docs/guides/ACTIONS.md`,
  `docs/features/SHADES.md`, `docs/features/shades/PLAN.md` (§9.4
  "Implémenté en P2-06", §19 q27), the Shades README table, précisions in
  P2-07, P2-08, P2-09, P2-16, P2-20.

## API exposée

- **Actions** (`shades/memory/actions.py`, module `shades`, surface `shade`,
  not delegable):
  - `memory.remember(level="member"|"guild"|"channel", category, key, value)`
    (LOW) → `done = {key, level, updated}`, `data = {remembered, visibility}`;
    refusals `memory_level|category|key|value|not_about_self|sensitive|
    personal_data|link|instruction|moderation|moderation_unavailable|cap|
    disabled|opted_out|not_allowed`, failure `memory_failed`;
  - `memory.forget(level, key)` (LOW), `memory_not_found` when nothing;
  - `memory.list()` (READ), at most 20 notes.
- **`shades.memory.schema`** (pure): `validate(Draft, *, other_names=())` →
  `Checked | Refusal(code, detail)`; `Note.from_row`, `Note.fact()`,
  `Note.export()` (the §9.2 JSON shape, no embedding); constants `LEVELS`,
  `WRITABLE_LEVELS`, `CATEGORIES_BY_LEVEL`, `VISIBILITIES`,
  `MAX_PER_SUBJECT`, `TTL_DAYS`, `DEPARTED_TTL_DAYS`; `narrowest(*scopes)`.
- **`shades.memory.scopes`** (pure): `member_scope`, `export_cap(settings)`,
  `effective_visibility(scope, cap, public_now)`, `usable_here(note, ...)`.
- **`shades.memory.retrieve`** (pure): `dedupe`, `select(notes, query, k)`,
  `to_chunks(notes, max_tokens)` (`ContextChunk("memory", ...)`), `cosine`.
- **`shades.memory.store`**: `write(bot, *, guild, channel, author_id, draft,
  shade_id, other_names, message_id, source) -> WriteResult`;
  `recall(bot, *, guild, channel, requester_id, request_text, max_tokens,
  shade_id, local_filter) -> List[ContextChunk]` (never raises; without
  `local_filter`, nothing from the current server); `usable_notes`,
  `forget`, `get_scope` / `set_scope`, `erase_user`, `export(bot, user_id)`,
  `member_left` / `member_returned`, `consolidate(bot)`,
  `embed(bot, texts, guild_id=)` (Redis-cached embeddings).
- **`shades.memory.extract`**: `schedule(redis, channel_id, conv_id, due)`,
  `take_due`, `run_due(bot, now=)`, `extract_conversation(bot, conv)`,
  `propose(llm, entries, guild_id=)`, `parse(text, entries)`.
- **`bot.db.memories`** (`ShadeMemoriesRepository`): see
  `docs/infra/DATABASE.md`.
- **`TurnState.names`**: `author_id → display name` of the turn's context
  (used to refuse a note naming someone else).
- **Config** `guilds.data.modules.shades.memory`:
  `{"guild": true, "channel": true, "export_cap": "same_shade"}`.
- **Custom ids**: `moddy:shades:mem:<owner>:page|export|wipe:<arg>[:ask|
  confirm|cancel]`, `moddy:shades:mem:<owner>:del:<page>`,
  `moddy:pref:shades:memscope:<owner>`, `moddy:shades:config:memory`,
  `moddy:shades:memcfg:back|opt:<name>|del|purge:<level>:<step>`.
- **Redis**: `shades:mem:extract` (ZSET), `shades:mem:done:{conv}`,
  `shades:mem:emb:{hash}`.
- **Eval**: `setup.memories`, `expect.prompt_contains`.

## §7 checklist

- [x] "Retiens que je joue à Valorant" is remembered on this server (and
  elsewhere per scope): `test_remember_i_play_valorant`,
  `test_recall_here_and_elsewhere`, eval `memory-fr-001`, `memory-fr-004`.
- [x] The member sees, deletes and exports their notes; total erasure
  includes them: `test_memory_panel_owner_only_delete_and_export`,
  `test_export_is_the_members_notes_as_json`,
  `test_total_erasure_includes_memory`.
- [x] No note reaches an audience without access: scope tests
  (`test_a_private_channel_note_never_leaves_its_server`,
  `test_visibility_is_recomputed_at_use`, `test_never_another_members_note`),
  recall without the local filter = nothing local, eval `memory-fr-005`
  (another server's private note and another member's note never reach the
  prompt).
- [x] Tests and `make eval-shades` (memory cases added) green: full suite
  below; `make eval-shades` → 33 scripted cases, all pass (run with
  `DISCORD_TOKEN=x` and the venv on `PATH`, as before).

Brief §6 tests: schema, forbidden categories, "X est un voleur" refused,
disguised instruction refused, scopes and server cap, private-channel note
never leaving its server, visibility recomputed, bounded retrieval,
extraction with a simulated LLM, full erasure, JSON export, persistent views
(`tests/test_persistent_views.py`) and localized commands
(`tests/test_command_localizations.py`).

## Decisions (most restrictive reading, PLAN §19 q27)

- Extraction writes **through `memory.remember`** (system surface): member
  notes only, audited like any action.
- Server notes need Manage Server, channel notes Manage Channels in that
  channel.
- Moderation at write is **fail-closed**.
- Unique per (level, subject, origin server, key); recall keeps the newest.
- A note of another server needs: its config readable now, a note born in a
  public channel, that channel public now and neither blind nor
  confidential.
- Memory chunks filtered out by the local confidentiality filter are just
  dropped; they never trigger the private-answer note.
- The JSON export contains the member's notes from private channels (they
  are theirs); "never exported" in the brief is read as "never leaves its
  server".
- `/shades` no longer has `default_permissions`, otherwise members could not
  see `/shades memory`; block / unblock were always checked in code
  (`_guard`), so nothing opens.
- An injection in the request makes the turn read-only: the write tool is not
  offered at all (eval `memory-en-002`); a subtler instruction reaches the
  memory filter and is refused there (`memory-en-001`).
- Not done (outside the brief or waiting for later sessions): purge offered
  when the module is disabled; "delete by shade" (only Moddy until P2-09);
  the `shade` level.

## Verification

- `.venv/bin/python -m pytest -q` — 5494 passed, 2 skipped, 1 failed: the
  known unrelated
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- `tests/shades/test_ram_budget.py`: Shades import stays under 16 MiB
  (≈ 16 300 KiB, below the `origin/shades` base of 16 352 KiB): handlers,
  parameter models, extraction and fakes are imported on first use.

## Handover (§9)

- **Note volume**: not measured (no test-server traffic yet). Bounds: ≤ 5
  proposals per sleeping conversation, ≤ 50 notes per member per server,
  ≤ 100 server notes, ≤ 20 per channel. Watch `action_runs` rows with
  `action_id = 'memory.remember'` (`surface = 'system'` = extraction) and
  their refusal codes.
- **Extraction cost** (catalogue placeholder prices, `gpt-5.6-luna`,
  $0.20 / $1.20 per Mtok, unverified): a conversation of ~20 lines ≈ 1.5 k
  input tokens + ≤ 400 output ≈ **$0.0008**; a long one (40 lines × 500
  chars) ≈ $0.0015. One call per conversation state (`shades:mem:done`).
  Embeddings (`text-embedding-3-small`): negligible, one per note write and
  one per turn only when a member has more than 8 usable notes.
- **Tuning ideas**: extract only conversations with ≥ 2 member lines; lower
  `MAX_NOTES` (8) if prompts grow; tune `retrieve.MIN_SIMILARITY` (0.15,
  applied only when ranking by similarity); measure the
  refusal mix of the extraction to tighten `INSTRUCTIONS`; check the
  `memory_rules.json` lists against real false positives ("malade" used
  figuratively, game slang).
- **Not covered by tests**: the cog loops themselves (`memory_extract_loop`,
  `memory_night_loop`, member listeners: thin wrappers, each iteration
  guarded) and the real PostgreSQL repository (no `SHADES_TEST_DATABASE_URL`
  on this Mac); the SQL follows the existing Shades repository patterns.
