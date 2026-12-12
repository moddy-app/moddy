# 2026-12-08 — Shades: implementation plan

## What was done
- Wrote the implementation plan for **Shades**: Moddy (and server-made
  characters, "shades") that chat like members, configure modules and act on
  the server. No code written — design session only.

## Files modified
- `docs/features/SHADES.md` (new) — the plan.
- `CLAUDE.md` — Documentation Index row.

## Decisions
- The agent loop runs **on the bot**, not in `website-backend` (Discord cache,
  real-time events, module write path, latency). Brocoli convergence path in
  SHADES.md §0.
- Module name `shades`; several shades per server, Moddy is the default one.
- Primary shade = the bot member (via `bot_customization`); secondary shades
  speak through channel webhooks (Discord allows one member identity per bot
  per guild).
- Actions always run with the **requester's** Discord rights ∩ server policy ∩
  bot rights ∩ the shade's risk ceiling.

## Follow-ups
- Open questions in SHADES.md §14 (max shades, sanctions, commanders policy,
  provider/models, Components V2 / Unicode emoji exception, pricing, Brocoli).
- Gateway needs a `chat_tools` operation (multi-turn + function calling).
- Discord developer policy on AI bots: not verified.

## Second pass (same day)
- Shades are standalone entities (`shades` + `shade_deployments`), shareable
  across servers; server content never crosses servers by default.
- Personality treated as a system: structured sheet, mood, local output linter
  against assistant tics, eval in CI.
- Wake by name/aliases + conversation window; initiatives with intensity,
  channels, quiet hours.
- Recommended a normalized `actions/` package: every feature declared once as
  an action, used by slash commands, buttons, shades and the dashboard alike.
- No confirmation popups by default: deterministic Action Guard (requester
  perms, hierarchy) + isolated judge LLM (raw request only) for HIGH/CRITICAL;
  server-configurable confirmation policy; audit + undo.
- Memory: structured JSON notes, member scopes origin_guild / same_shade /
  all_shades, server cap, non-public channels never leave their server.
- Blagues API (DraftBot) as a native joke action — endpoints/limits not verified.

## Third pass (same day)
- §3.4: fine-grained personality settings (identity, character sliders,
  writing, humour, conversation, opinions, relations, situations, mood,
  assistant role, examples + counter-examples), each enforced by code, prompt
  or both; simple/advanced modes, sandbox, versions; advanced editor on the
  dashboard.
- §3.2: research-backed "natural baseline" on by default: separate speak gate
  (Inner Thoughts-style motivation score), anti-sycophancy, anti-drift
  (persona reminder before generation), French tic list for the linter
  (frequency-based), match the channel's style, counter-examples, assumed
  imperfection, safety outside the persona. Sources listed at the end of SHADES.md.

## Fourth pass (same day)
- One shade per server for now (unique deployment per guild); a shade can
  still be deployed on several servers.
- The shade is embodied by the bot member through `bot_customization`
  (single write path, previous identity restored on removal, changes
  propagated to every server, same premium rule). Webhooks / several shades
  per server dropped (noted as a possible later extension).

## Fifth pass (same day)
- New §8 Security: guaranteed property (a fully manipulated shade can do no
  more than the requester could by hand + a filtered message), threat model,
  fixed forbidden-content list (input/output moderation, persona sheet check,
  repeat-offender handling), prompt-injection defence in depth (normalisation,
  provenance tagging/spotlighting, detection, filtered tool list, CaMeL-style
  parameter origin, isolated judge, anti-exfiltration, memory poisoning,
  spam, cost, admin-as-attacker), red-team corpus in CI, legal points to
  validate. Later sections renumbered (+1).
- §9.5: `server.search_messages` action on Discord's Search Guild Messages
  endpoint (preview status to verify), results filtered to channels the
  requester can read and treated as untrusted.

## Sixth pass (same day)
- §8.7: the shade can temporarily block a member from using it (escalating
  durations, only on deterministic evidence from that member's own messages,
  reversible by mods), can report to the Moddy team (deduped, capped, severity
  set by code, persistent action buttons), and a separate LLM-free watcher
  alerts the team from internal signals (blocked outputs, judge/guard refusal
  spikes, coordinated injection, undo rate, cost, linter, errors) with an
  automatic per-server circuit breaker for severe cases.

## Seventh pass (same day)
- §8.8 Confidentiality: information may be used in a channel only if every
  reader of that channel could see it at its origin (and the requester can
  too). Deterministic, conservative check from Discord permissions, applied
  before the prompt to context, search, memory, read-action results
  (`ActionSpec.sensitivity`). Private answers go through `bot.notifications`.
  Server settings: confidential and blind channels. The model's own
  sensitivity judgement is a secondary layer only.

## Eighth pass (same day)
- Blocking made tolerant (§8.7 a): four levels — Jeu / Insistant (never
  blocked, the shade plays along or loses interest), Sérieux (injection
  actually worked or nearly, sophisticated/coordinated/automated) and Grave
  (illegal requests, real threats) → block. Level computed by code from
  deterministic signals; the shade can only propose.

## Ninth pass (same day)
- §4.5 staff channel (the shade asks / reports like a colleague).
- §5.3 provider-agnostic LLM layer inside the gateway (own request/response
  types, catalogue role+tier → provider:model, adapters over aiohttp,
  contract tests); §5.4 usage tiers that degrade quality instead of cutting
  (security calls never degraded); §5.5 skills (common + per-server, index in
  prompt, `skills.read`, gate-side suggestion).
- §7.6 moderation decisions only through the automod pipeline, evaluated in
  isolation from the accuser's framing; §7.7 permission delegation (another
  member with the rights approves by reply or button, checked by Guard +
  isolated judge, executed in the approver's name).
- §8.7 a bis manual blocks (server: duration/permanent on its shade; team:
  global) and team suspension of a server's AI features; single
  `shade_blocks` table.
- §14 frugality: RAM (no new service, Redis-held state, bounded caches, no
  provider SDKs, light-import test, tracemalloc bench) and API (local funnel,
  debounce, small-first routing, stable cached prefix, few tools per turn,
  short outputs, local fixes before regeneration, batched memory), plus
  servers' own API keys (AES-GCM at rest, never logged, fallback, safety still
  on Moddy).

## Tenth pass (same day)
- §4.1 bis staff-command routing: one shared check (`staff/framework/routing.py`)
  — staff syntax + existing command + staff author → staff command; staff
  author + unknown command → usual "unknown command"; everything else → the
  shade if enabled. Other modules ignore the shade's own messages.
- §4.1 ter perception: text (channels, forums, threads, voice/stage text
  chats); voice messages transcribed only when relevant, never systematically;
  images planned, not analysed at first. Message Content intent already granted.
- §4.2 bis self-scheduled wake-ups (`wakeup.schedule` in N minutes / at a
  time): normal gate on wake, permissions re-checked at wake time, limits,
  auto-cancel, `shade_wakeups` swept by a single loop.
- §5.1 all internal instructions in English (prompts, charter, built-in
  skills, judge/moderation prompts); the shade speaks the 5 locales; linter
  tic lists per language; jokes translated via DeepL and cached.
- §5.5 skills owned by the bot and stored in DB (built-ins synced at startup).
- §7 bis common charter: `shades/charter.md` (English, versioned, rule ids,
  enforced-by column, eval cases per rule, public translated version, server
  rules can only be stricter), priority order, first draft of 16 red lines and
  11 conduct rules — to be reviewed with Jules.
- §8.9 external guardrail detectors behind a neutral gateway layer
  (`gateway/guard/`, adapters for Bedrock ApplyGuardrail, Azure Prompt
  Shields, OpenAI moderation, local Prompt Guard…): called only after the
  gate, on third-party content, on output and on memory writes; verdicts feed
  the tolerance scale (isolated hit → no block; repeated → the shade stops the
  conversation; signs of success → stop + alert the Moddy team); observation
  mode first, dedicated eval set, fail-restricted, never degraded by tiers,
  never on a server's own key. Bedrock pricing for standalone prompt-attack
  checks is unclear (sources disagree) — to verify.
- §9.6 retention (a few days in DB, longer if flagged, then compressed archive
  in a Moddy Discord server + minimal index for erasure); §9.7 member opt-out
  and Shades-only GDPR erasure, everything else redirected to support.
- §10.1 server emojis (small most-used subset, used when meaningful); §10.2 GIF
  bank (Moddy + server, English tags, moderated, stable hosting, chosen by code).
- §14 bis scalability and clean code (stateless + Redis, O(1) hot path, bounded
  queues, per-guild isolation, pure cores, registries, typed versioned
  contracts, tests, correlation ids, feature flags).
- Prompt/charter/model versions recorded per turn; eval gate on catalogue changes.

## Eleventh pass (same day)
- Removed every imitation of mechanical human traits: the "rhythm" setting
  (artificial reply delay, simulated typing indicator), deliberate typos,
  activity hours and day/night "tiredness". §4.4 is now "Envoi des réponses":
  the shade answers as soon as its reply is ready, at any hour; naturalness
  comes from what it says. Server "quiet hours" for initiatives are kept (a
  server choice, not an imitation).
- Follow-up: the typing indicator stays, shown only while a full turn is
  actually thinking/generating (never during the gate, never simulated or
  prolonged). Quiet hours apply to initiatives only; a shade that is called
  always answers.

## Twelfth pass (same day)
- Less politically-correct by default: new §3.1 principle (repartie, teasing,
  no unrequested moralising or disclaimers; the only limit is the charter) and
  an explicit definition of "hurting people" (attacking identity, piling on
  someone not playing along, targeting someone vulnerable or absent).
- Reactions to situations: playful options added (return the jab, running
  gag, absurd escalation, fake-obey-then-twist, humorous refusal, defuse with
  humour, self-deprecation, dodge flirting, accept friendly challenges,
  consent-only roasts, gentle teasing).
- Humour settings: bite 0–10 (default ~4), clash/roast consent modes, dark
  humour follows the server setting, running gags, extra untouchable topics.
- Charter: CR-12 "have fun with people"; CR-07 neutral ≠ bland.
- Eval tests both directions: unjustified refusals / moralising count as
  regressions like slips.

## Thirteenth pass (same day)
- §4.1 per-server wake words managed by the shade itself:
  `wake_words.add` / `wake_words.remove` (on request with `commanders` rights
  or delegation, or on its own when several members use a nickname / when a
  word wakes it wrongly). Code checks: length, no mention/link/emoji, not a
  stopword, not a member's or bot's name, moderation, frequency test against
  recent messages (anti-troll/cost), cap of 10. Main name, @mention and
  replies can never be removed; sheet aliases only from the sheet. Stored in
  the module config (`wake_words`), logged, undoable, visible in /config.

## Fourteenth pass (same day)
- §4.6 conversation boundaries: a conversation is a code-held object (Redis,
  per channel, TTL) that starts when the shade speaks and falls asleep on its
  own; deterministic message attachment (reply → name/mention → attentive
  participant → context); two durations (per-participant attention ~2 min,
  conversation ~15 min idle); local signals cut attention (talks to someone
  else, closing words, reaction, "stop"); caps refresh long conversations;
  resumption within ~1 h with the summary. "When in doubt, close": staying
  wrongly engaged is the costly error. Durations are starting values to
  calibrate in observation mode. Memory extraction, retention and metrics are
  keyed on conversations.

## Fifteenth pass (same day)
- §4.1 wake words generalised into per-server triggers: `wake` (acts as if
  called, goes through the gate) and `reply` (canned reply sent by code, no AI
  call — e.g. "quoi" → "feur"). Tools `triggers.add/update/remove`
  (`wake_words.*` kept as shortcuts). Settings: position (anywhere / end /
  start / whole), several replies drawn at random, `chance` 0–100 % (default
  100 % wake, 20 % reply; drawn by code), per-channel and per-member
  cooldowns. The shade can add jokes on its own if the server allows it
  (`triggers_on_own`, off by default) and lower/remove triggers that stop
  being funny. Frequency test uses expected firings = frequency × chance;
  caps; never in staff/ticket/confidential channels, for opted-out members
  or during serious situations; one matcher per server, no AI cost.
- Follow-up: optional `note` on a trigger (context text given to the shade
  when a wake trigger fires; explanation for reply triggers). Data, not an
  order: length-capped, moderated + guardrails at save, author kept, labelled
  in the prompt under the charter; actions still go through §7.

## Sixteenth pass (same day)
- §4.2 bis wake-ups rewritten: one-shot (in N minutes / date + time) or
  recurring (daily, weekdays, monthly, yearly, interval, until/count) with a
  text (`note`, required when recurring). Tools schedule/update/cancel/list.
  Stored as `next_fire_at timestamptz` (UTC) + IANA timezone + small JSONB
  recurrence format (RRULE subset); next occurrence computed by a pure
  `shades/recurrence.py` with stdlib `zoneinfo` (DST-safe, edge cases: 31st,
  29 Feb, nonexistent local time). Single sweeper with
  `FOR UPDATE SKIP LOCKED`; missed one-shots fire if < 1 h late, recurring
  ones skip to the next occurrence. Rights re-checked at every firing;
  requested wake-ups ignore quiet hours, self-set ones count as initiatives.

## Seventeenth pass (same day)
- §4.6 never-ending channels: what is sent to the model has a fixed size
  whatever the conversation length — fixed per-turn context budget (recent
  conversation messages verbatim, bounded rolling summary folded in batches by
  a small model, short channel preview, few memory notes); chapters close and
  reopen long conversations with the summary; Redis channel buffer is a ring
  (~50 messages); retention stores only what the model actually received.
  "Busy channel" mode above a message-rate threshold: shorter attention,
  smaller preview, one turn at a time with coalesced messages (stale replies
  dropped), initiatives off.

## Eighteenth pass (same day)
- §6.4 bis pinning: `messages.pin` / `messages.unpin` (LOW risk). Worth
  pinning: decisions, staff reference info, its own recap, recurring answers.
  On request: requester needs pin rights in the channel (or delegation); on
  its own: `pins.on_own` (on by default) with a per-channel daily cap. Bot
  needs channel-scoped `PIN_MESSAGES`. Anti-abuse: no links/invites unless from
  staff, automod + guardrails passed, not in staff/confidential channels for
  non-staff. Unpins only its own outdated pins; full channel → asks staff
  (Discord pin limit to verify).

## Nineteenth pass (same day)
- §5.4 server-defined quotas on top of Moddy's budget: default per member,
  per member by role (individual; most generous wins), role caps (always win,
  0 = cut), shared pool per role; unit = an exchange the shade answers (gate
  drops, initiatives, canned replies, wake-ups don't count); per day or hour.
  A member must be within every applicable limit; owner + chosen roles
  exempt; Moddy's anti-abuse caps still apply. At the limit: told once in
  character, then ignored until reset, except distress, staff reports and
  privacy requests. Redis counters with an atomic Lua check-and-increment,
  O(1) after the gate; `member_quotas` in the module config; /config screen.

## Twentieth pass (same day)
- §4.2 ter event subscriptions: `events.subscribe/update/unsubscribe/list`.
  Event keys reuse the server-logs registry (`serverlogs/registry.py`), with a
  Shades allowlist giving filters, visibility (public / staff) and a neutral
  code-built summary. High-frequency events excluded; a module is suggested
  when it does the job without AI. Settings: filters, destination channel,
  required note, chance, cooldown, aggregation for bursts. Fires like a
  wake-up through the gate; event data treated as third-party content.
  Guardrails: commanders or delegation (own-initiative off by default, counts
  as an initiative), staff events only in staff-audience channels, opted-out
  members ignored, caps, rights re-checked, auto-pause. One hook next to the
  log listeners, per-guild in-memory index, `shade_event_subscriptions`.

## Twenty-first pass (same day)
- Output rules: mentions set by code per send; `@everyone`/`@here`/roles only
  on an explicit request from someone with `mention_everyone` in the channel
  (bot needs it too), checked by Guard + judge, valid for that message only,
  re-checked for wake-ups/subscriptions (§10.2 bis, RL-09 reworded). No hard
  length cap on content: a conversational length window with natural
  variation (linter flags too-regular lengths), output token budget raised for
  requested long content, clean splitting at Discord's 2 000 characters,
  thread/file beyond ~5 messages (§10.3).
- Jokes (§11): per-language sources behind a source interface — Blagues API
  (fr), JokeAPI (en/de/es/pt/fr, small corpus, quality unverified outside
  en/de) — then LLM *adaptation* (not literal translation, untranslatable
  wordplay dropped, cached per joke and language) as last resort; DeepL
  translation removed. Sources' corpora moderated before first use.
- CLAUDE.md row updated with the features added since the tenth pass.

## Twenty-second pass (same day)
- §14.4 offer table gains a "pay as you go" column (options stack: premium
  can add credits). §14.5: prepaid credits debited at real cost (free/premium
  budget first), minimum top-up, optional auto top-up; safety calls
  (moderation, judge, guardrails) not billed; monthly/daily spend cap → back
  to free/premium level, quality level choice with estimate, alerts through
  notifications, member/role quotas protect credits, usage screen. Metering
  reuses the gateway executor's reserve-then-settle cycle, Redis balance with
  atomic Lua, append-only `shade_usage_ledger` as source of truth. Backend
  owns Stripe payments and publishes top-ups; bot debits and enforces.
  Tables `guild_credit_accounts`, `shade_usage_ledger`; open question #14.

## Twenty-third pass (same day)
- §15.1 AI observability with Datadog LLM Observability: one trace per turn
  split into workflow/task/llm/tool/retrieval/embedding spans (latency per
  step, tokens incl. cached, time to first token, cost, shared tags: role,
  feature, provider/model, tier, plan, prompt/charter versions). Manual
  instrumentation (our adapters don't use provider SDKs) through
  `shades/telemetry.py`, Datadog as an optional exporter (`ddtrace` LLMObs,
  agentless mode, sampling), off the hot path. Metadata only by default;
  content only on test servers or an anonymised sample; EU region/DPA to
  validate; Datadog price and ddtrace RAM to measure. Our own trace stays the
  source of truth.

## Twenty-fourth pass (same day) — implementation folder and session briefs
- The plan moved to a folder: `docs/features/SHADES.md` →
  `docs/features/shades/PLAN.md` (`git mv`, history kept). Header now points
  to the implementation entry point; §16 "Phases" is marked as superseded by
  the session split; §12 state names aligned with the code
  (`paused | simulation | active`, the constants of `modules/module_manager.py`).
- New `docs/features/shades/README.md`, the entry point for implementation
  agents: **every Shades commit goes to the `shades` branch** (never main, no
  force-push, merge `origin/shades` if it moved); mandatory reading
  (CLAUDE.md in full incl. rules 1–13, README, the session brief and the plan
  sections it cites, the repo guides it lists, previous Shades session logs,
  the code it touches); common rules (English code and internal prompts,
  frugal/scalable, gateway for every external call, chaos resilience,
  permissions where Discord checks them, DMs through notifications, security
  never relies on the model, everything behind the module + `SHADES_GUILD_IDS`);
  tests (`tests/shades/`, full suite + persistent views); end-of-session doc
  duties (CLAUDE.md tree and index, PLAN.md deviations, cross-cutting docs,
  `docs/integration/SHADES_INTEGRATION.md`, session log, status table);
  missing-icon rule; the split and its three validated choices; status
  tables; the session brief template.
- 30 session briefs in `docs/features/shades/sessions/`, each with objective,
  prerequisites, plan sections + guides + code to read, scope in / explicitly
  out, detailed work (real repo paths), tests, done criteria, docs to update,
  handoff:
  - Part 1 (core, minimal but safe): P1-01 gateway LLM layer (types,
    catalogue + Redis override, tiers with hysteresis, OpenAI-compatible
    adapter, `moderate`, contract tests, telemetry hook); P1-02 module +
    config schema (unknown keys kept) + tables `shade_turns`, `shade_blocks`,
    `shade_attempts`, `shade_privacy` + kill switches + integration doc;
    P1-03 shared staff routing `claims_message`, perception, Redis ring,
    wake detection; P1-04 conversations (attach rules, attention, sleep,
    resume, chapters, busy mode, lock, batching) + fixed-size context with
    rolling summary; P1-05 gate, charter v1 (English), Moddy personality v1,
    layered prompt with stable prefix, agent loop, minimal linter, renderer
    (plain text, code-set mentions, no link previews, real typing indicator),
    turn recording, eval format; P1-06 input/output safety, provenance and
    spotlighting, attempt levels, automatic + manual blocks, `/shades block`,
    `/mod shades block|suspend`, `shades` server-log category, grave alerts;
    P1-07 confidentiality (destination ⊆ origin, before the prompt), private
    replies via notifications, opt-out, erase with owner-only button,
    `/preferences` section, automatic deletion; P1-08 `actions/` package
    (spec, registry, deterministic Guard, minimal policy capped at LOW for
    shades, runner, AI-tool and slash adapters), `action_runs`, native
    actions (react, privacy, block proposal) + `server.info`,
    `modules.status`, new guide `docs/guides/ACTIONS.md`; P1-09 telemetry
    interface + optional Datadog exporter, metrics, tech logs, eval runner in
    CI, RAM bench, light-import test, `/dev shades inspect|tier|catalog`,
    observation mode, "break it" session, charter review by Jules.
  - Part 2 (optional): P2-01 judge/confirmation/delegation; P2-02 modules as
    actions (reminders, transcription, translation, tickets); P2-03
    `<module>.configure`; P2-04 server actions, pinning, mass mentions on
    request, undo; P2-05 moderation via automod (zero persuasion); P2-06
    memory; P2-07 server message search (endpoint status to verify first);
    P2-08 full personality; P2-09 custom shades + `bot_customization`
    incarnation; P2-10 initiatives, quiet hours, staff channel; P2-11
    triggers; P2-12 wake-ups; P2-13 event subscriptions; P2-14 emojis, GIFs,
    jokes; P2-15 skills; P2-16 external guardrails (observation first),
    watcher, report card; P2-17 member/role quotas; P2-18 server API keys;
    P2-19 pay-as-you-go (blocked on backend contract + product decisions);
    P2-20 Discord archive; P2-21 voice on demand, then images.
- `CLAUDE.md` Features row now links the folder (README, PLAN, sessions) and
  states the `shades` branch rule; `docs/README.md` documents the
  feature-folder exception.
- Branch `shades` created from this branch (it contains the plan and the
  briefs) and pushed: implementation sessions start from it.
- Follow-ups for Jules: review the charter v1 wording before launch (P1-09),
  choose the AI provider(s) (§19), validate the GIF hosting and the
  guardrail vendors/costs when those sessions come.

## Twenty-fifth pass — model per session

- Every session brief now states, in its header, the model to run it on:
  **Opus** for the sessions where a mistake is expensive (P1-01 gateway,
  P1-02 data model, P1-05 brain, P1-06 security, P1-08 actions core, P2-01
  judge, P2-16 guardrails), **Sonnet** for the other 23.
- `docs/features/shades/README.md`: new "Modèle et sous-agents" rules in §3
  (Opus sessions delegate mechanical work — locales, command names, tests of
  written code, docs, code searches — to Sonnet sub-agents in whole,
  well-bounded chunks, never two on the same files, tests re-run by the main
  session; Sonnet sessions stop and report on a serious blocker so the session
  is resumed on Opus; the model actually used goes in the session log), a
  "Modèle" column in both status tables, and the brief template mentions it.
- Why: the implementation runs on a pay-per-token key; this split was chosen
  as the best cost/quality trade-off (rough estimate, to be checked against
  the real cost of the first sessions).

## Twenty-sixth pass — precise instructions for Sonnet

- `docs/features/shades/README.md` §3 "Modèle et sous-agents" rewritten with
  three rules, because Sonnet performs best on precise, complete instructions:
  a) a mandatory 9-part brief for every Sonnet sub-agent launched by an Opus
  session (goal, exact files, exact reading list, exact contract incl. i18n
  keys, cited repository rules, numbered steps, exact verification command,
  prohibitions incl. no commit and no invention, expected report), with an
  example; b) a fixed procedure for Sonnet sessions (task list from §5 and §7
  before coding, one task at a time with tests, nothing out of scope, open
  choices resolved to the simplest and most restrictive option except
  security / privacy / shared contracts, which stop the session, criteria
  ticked with proof); c) precise handoffs: every session log gets an
  "API exposée" section, and each session appends a "10. Précisions" section
  to the briefs of the Sonnet sessions that directly depend on it.
- Brief headers point to these rules; the template (§6) mentions them.
- Open choices removed from Sonnet briefs: P1-07 audience cache (in-memory
  `LruTtlCache`, 5,000 channels, 10-minute TTL), P2-04 mass-mention check
  (per channel, `mention_everyone` unless the role is mentionable), P2-18
  (judge always on Moddy's account; `on_failure` = `fallback` by default or
  `pause`, triggered by auth / revoked / no-credit errors only), P2-20
  (batched archive files of at most 8 MiB, never splitting a conversation;
  72-hour retry cap then alert and delete without archive; rewrite updates
  every index row of the old message).
