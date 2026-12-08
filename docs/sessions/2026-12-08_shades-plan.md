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
