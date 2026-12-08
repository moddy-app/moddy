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
