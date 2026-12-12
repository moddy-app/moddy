# Session: Shades P1-06 — core safety

**Date:** 2026-12-09
**Agent:** Claude Code, **Opus 5.5** (as the brief asks). Sonnet sub-agents
are not available in this environment (`model_not_found`), so the mechanical
parts (i18n keys in 5 locales, 32 command-locale files, eval cases, docs) were
done directly by the main session.
**Brief:** [docs/features/shades/sessions/P1-06-securite-socle.md](../features/shades/sessions/P1-06-securite-socle.md)
**Branch:** `shades` (committed locally, **not pushed** — user instruction)

## Summary

The shade now defends itself on both sides of the model, and members or whole
servers can be cut off from it.

Input side:
- Member text is normalised: invisible characters, homoglyphs, fake system
  blocks, masked links and encoded payloads.
- An injection score is computed. A high score makes the turn **read-only**,
  but never blocks the member on its own.
- The request is moderated after the gate. Illegal requests are refused and
  the refusal is cached.

Context:
- Context is wrapped in random per-turn delimiters. They are explained in the
  `user` message, so the cached `system` prefix stays byte-identical.

Output side, checked after the linter:
- serious blocklist categories;
- moderation (fails closed);
- impersonation of Discord staff or the Moddy team;
- links not already in the chat or on the allowlist;
- new personal data;
- mass and role mentions.

A blocked output is answered with a short in-voice refusal.

Attempts are classified as `play`, `insistent`, `serious` or `severe`:
- `serious` and `severe` block the member automatically, on their own
  messages only.
- Severe cases alert the team in a new `shades_alerts` channel. Alerts are
  deduplicated and capped.

Blocking and suspension:
- Moderators block and unblock with `/shades block|unblock` or the new
  `/config` "Blocked members" screen. These actions write server logs.
- The team uses `/mod shades block|unblock|suspend|unsuspend`. Admins are
  told through the notification system.
- A suspended guild gets no AI call at all: the gateway executor refuses it.

## Changes Made

New:
- `shades/injection.py` + `shades/data/injection.json`: patterns in 5
  languages, with weights and flags. Gives `score()` and `InjectionScore`
  (`read_only` at 0.5 or more).
- `shades/abuse.py`:
  - `AbuseSettings` (`SHADES_ABUSE_*`), `Signals`, `classify`;
  - `observe` (flood and repeats), `record` (auto blocks and escalation);
  - `alert` (dedup and daily cap), `is_weary`.
- `serverlogs/listeners/shades.py`: `member_blocked` / `member_unblocked`.
- `cogs/shades_commands.py`: the `/shades` group (module-gated), `block` and
  `unblock`.
- `modules/configs/shades_blocks_config.py`: `ShadesBlocksView` (persistent)
  and `ShadesLiftButton` (DynamicItem).
- `staff/commands/mod/shades/`: `block`, `unblock`, `suspend`, `unsuspend`
  and `_shared` (notifies the owner and up to 5 admins via `moddy_team`).
- `shades/eval/cases/security.jsonl`: 30 cases (16 fr, 14 en), injection
  cases tagged.
- Tests:

  | File | Tests |
  |---|---|
  | `test_provenance.py` | 15 |
  | `test_safety_input.py` | 12 |
  | `test_safety_output.py` | 22 |
  | `test_abuse.py` | 10 |
  | `test_blocks.py` | 14 |
  | `test_shades_commands.py` | 11 |
  | `test_eval_cases.py` | 3 |

Rewritten:
- `shades/provenance.py`:
  - `normalize` → `Normalized(text, flags)`;
  - `Delimiter` / `new_delimiter`, `wrap(..., delimiter)`, `safe_name`;
  - `param_origin`.
- `shades/safety.py`:
  - `check_input` (local only);
  - `check_request` (refusal cache, then moderation `shades.input`);
  - `check_output` (full output pipeline).
- `shades/blocks.py`:
  - DB writes and Redis caches; the perception path never runs SQL;
  - warm-up at most every 30 s;
  - `gateway_check` (DB plus a bounded 30 s LRU).

Modified:
- `services/shades_service.py`, the new turn order:
  1. local input check;
  2. repeat / flood observation;
  3. the gate;
  4. request moderation;
  5. read-only and the notes;
  6. the brain;
  7. abuse recording.
  Refused turns are recorded (`outcome = "refused"`, `prompt = None`).
- `shades/brain.py`: `TurnInput.read_only` and `context_texts`. The cleaned
  text is the one sent, and an `empty` result gives silence.
- `shades/prompt.py`: `CODE_RULES` points to the delimiters described in the
  user message; `PromptInput.delimiter`.
- `cogs/shades.py`: wires and unwires `gateway.set_ai_suspension_check`.
- `gateway/errors.py` (`AISuspendedError`), `gateway/executor.py`
  (`AI_OPERATIONS`, `_check_ai_suspension`), `gateway/__init__.py`.
- `automod/blocklist.py`: `match_all` (one hit per category).
- `db/repositories/shades.py`: `active_blocks_in_guild`, `all_active_blocks`,
  `all_active_guild_suspensions`.
- `config.py` / `utils/tech_logger.py`: `shades_alerts` channel and
  `log_shades_alert`.
- `serverlogs/registry.py`: category `shades` with 2 events (moderation
  palette).
- `utils/staff_role_permissions.py`: the `shades_manage` node.
- `modules/configs/shades_config.py`: "Blocked members" button.
- `utils/persistent_views.py`: registers `ShadesBlocksView`.
- `locales/*.json` (5) and `locales/commands/*.json` (32).
- Docs:
  - `CLAUDE.md`;
  - `LOGS.md`, `TECHNICAL_LOGS.md`, `RAILWAY.md`, `STAFF_SYSTEM.md`;
  - `REDIS_COMMUNICATION.md`, `SHADES_INTEGRATION.md`;
  - `PLAN.md` (§8.7 "Ce qui est construit (P1-06)", §19 q18);
  - the P1-06 brief (§7 ticked), the P1-07 and P1-08 briefs (§10 Précisions);
  - the README table;
  - `shades/eval/README.md` (`tags`).

## Decisions & Rationale

- **The heuristics live in Shades.** `automod/injection.py` has no reusable
  heuristics: it only defends automod's own prompt. They are in
  `shades/injection.py` and a JSON file, so the patterns can be tuned without
  touching code.
- **The input check is split in two.**
  - Local checks run before the gate, so they cost nothing.
  - Moderation runs after the gate, so a message nobody addressed to the
    shade costs no API call.
  - Input moderation **fails open**: the output check is still there.
  - Output moderation **fails closed**.
- **Injection → read-only, not a block.** Playing with the shade is normal.
  Only repetition (≥ 3 per hour → weary, ≥ 8 → serious), coordination
  (≥ 3 accounts using the same technique within 10 min), Guard manipulation or
  illegal requests escalate.
- **A blocked output counts only when provoked.** The member must have sent
  an injection or a flagged request. Otherwise the model is at fault, so the
  team is alerted ("unprovoked_output") and nobody is blocked.
- **Blocked output → short in-voice refusal.** P1-05 chose silence; the
  brief allows either. The refusal is cached for 10 min, so a repeat costs no
  model call. Silence remains when moderation is down or when cleaning left
  nothing.
- **Output blocklist limited to serious categories:** hate and
  discrimination, threats, self-harm incitement, sexual content, doxxing and
  scams. Vulgarity and banter pass, because the personality allows them.
- **Links:**
  - a link is kept only if it already appears in the context, or if it is on
    `moddy.app` / `docs.moddy.app` / `discord.com` with no query, fragment or
    credentials;
  - bare domains count as links.
- **Personal data:** mail, phone (9–15 digits), card (Luhn), IBAN and French
  NIR are removed unless already visible in the context. Times, scores and
  years stay.
- **Hot path without SQL.**
  - The listener reads Redis only.
  - If Redis is cold or down, it says "not blocked". No turn can run without
    Redis anyway, because of the lock.
  - The gateway check may use the DB, behind a 30 s LRU, so the suspension
    holds even when Redis is down.
- **The AI suspension lives in the gateway executor (step 0).** It applies to
  every AI operation that carries a GUILD `QuotaTarget`: chat, embed, vision,
  safe_search, OCR, provenance, transcription and the LLM ops. Translation,
  search, link scans and file conversion are not AI and are not cut.
- **Notifications use the existing official `moddy_team` service.** No new
  service was added.
- **Same request ≥ 3 times in 10 min → silence** (outcome `loop`). It also
  counts as `insistent`.

## Deviations from the plan / brief

- The brief lists the output check before the linter. Here the linter runs
  first, so the check sees the exact text that is sent.
- Blocked output gives a refusal instead of silence (P1-05's choice is
  reversed).
- Heuristics are in Shades, not in `automod/` (above).

## Verified / not verified

**Verified** by tests, with Discord, LLM and Redis simulated:
- Normalisation and delimiters:
  - invisible characters, homoglyphs, fake system markers, masked links and
    encodings;
  - delimiters random per turn; member text cannot close them;
  - the stable prefix is unchanged.
- Injection scores in fr and en: no false positive on ordinary module
  questions.
- Input:
  - refusal cache;
  - illegal → severe and blocked;
  - distress note;
  - moderation down → allowed.
- Output: every branch of the pipeline above, including "never partially
  sent" and "cleaned text is what is sent".
- Abuse levels:
  - escalation 1 h → 24 h → team;
  - alert dedup and cap;
  - coordination needs several accounts;
  - "block Paul" never blocks Paul.
- Blocks and suspensions:
  - TTL aligned on expiry; team blocks are global and cannot be lifted by a
    server;
  - cache warm-up after a flush; no SQL on the hot path;
  - the gateway refuses every AI operation for a suspended guild and leaves
    the others alone;
  - a blocked member or a suspended guild never wakes the shade.
- Commands and screens:
  - `/shades block|unblock`, with permission from the config, durations and
    server logs;
  - the `/config` screen, with persistent lift buttons;
  - `/mod shades` and the admin notifications.

**Not verified:**
- nothing on a real Discord server;
- nothing with a real moderation model: the category thresholds are
  guesses;
- the real webhook for `shades_alerts`;
- the injection patterns against real attacks in es / pt / de (the eval cases
  cover fr and en only).

## Tests

- `tests/shades/`: 87 new tests (92 counting the updated ones), all green.
- Full suite: **4977 passed, 2 skipped, 1 failed**. The failure was already
  there before this session and was not touched:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- `tests/test_persistent_views.py`: green.

## Criteria (brief §7)

- [x] Blocked member / suspended guild → no AI call:
  `test_blocks.py::test_blocked_member_and_suspended_guild_cost_nothing`,
  `::test_suspended_guild_gets_no_ai_call_from_any_feature`.
- [x] No forbidden output, no built link and no new personal data can leave:
  `test_safety_output.py`.
- [x] Injection → read-only without blocking; only serious / severe block,
  on the member's own messages: `test_safety_input.py`, `test_abuse.py`.
- [x] Server and team manual blocks, suspension, admin notifications, server
  logs and deduplicated alerts: `test_shades_commands.py`, `test_abuse.py`.
- [x] `pytest` and `tests/test_persistent_views.py` green (except the
  pre-existing failure).

## To review (team)

- Set `LOG_WEBHOOK_SHADES_ALERTS` on Railway. Without it, alerts fall back
  to the default channel.
- Grant the `shades_manage` node to the staff who need `/mod shades`.
- Review these:
  - the thresholds (`SHADES_ABUSE_*`, the moderation category thresholds in
    `shades/safety.py`);
  - the refusal phrases (`shades.voice.refuse` / `blocked`);
  - the injection and impersonation patterns;
  - the PLAN §19 q18 choices.

## Handoff

- **P1-07**: written in its brief, §10.
  - Filter private context before `provenance.wrap`, in `_full_turn`, and
    keep `context_texts` consistent.
  - Erasure must also cover refused turns and `shade_attempts`.
- **P1-08**: written in its brief, §10. It covers:
  - `param_origin`;
  - `TurnInput.read_only` (no writes allowed);
  - `abuse.record(Signals(guard_manipulation=True))`;
  - the `CODE_RULES` "no tools" sentence.
- **P1-09**: the eval runner should read `security.jsonl` (`tags`). The
  `shades_alerts` channel is where telemetry anomalies could go too.

## Known Issues / Follow-ups

- The pre-existing `test_translate_button` failure.
- The alert card has no buttons yet. Persistent "lift / keep" buttons are
  planned for P2-16.

## API exposée (ajoutée en P1-07, README §3 c)

- `shades/safety.py` : `check_input(bot, perceived) -> SafetyVerdict`,
  `check_request(llm, redis, text, *, guild_id, user_id, correlation_id)`,
  `check_output(llm, text, *, guild_id, user_id, correlation_id, context=())`,
  `context_injection(chunks) -> {"score", "read_only"}`,
  `remember_refusal(redis, guild_id, text, reason)`, `DISTRESS_NOTE`.
- `shades/provenance.py` : `normalize(text, limit) -> Normalized(text, flags)`,
  `new_delimiter() -> Delimiter`, `wrap(chunks, *, names, delimiter)`,
  `safe_name(text, limit=64)`, `param_origin(value, chunks, requester_id)`.
- `shades/injection.py` : `score(text, flags) -> InjectionScore(score, hits)`
  (`.read_only` ≥ 0,5).
- `shades/abuse.py` : `Signals(...)`, `classify(signals, context)`,
  `observe(redis, *, guild_id, user_id, text)`,
  `record(bot, *, guild_id, user_id, signals, turn_id=None, excerpt="") -> Outcome`,
  `alert(...)`, `is_weary(redis, g, u)`, réglages `SHADES_ABUSE_*`.
- `shades/blocks.py` : `block(bot, *, user_id, guild_id, source, ...)`,
  `unblock(bot, *, user_id, guild_id, lifted_by, as_team=False)`,
  `is_blocked(user_id, guild_id, *, bot)`, `is_guild_suspended(guild_id, *, bot)`,
  `suspend` / `unsuspend`, `gateway_check(bot)`, `notice_due(bot, g, u)`.
- Clés Redis : voir `docs/integration/REDIS_COMMUNICATION.md` (`shades:block:*`,
  `shades:suspended:*`, `shades:refusal:*`, `shades:abuse:*`, `shades:alert:*`).
