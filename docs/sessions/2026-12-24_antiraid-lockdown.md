# 2026-12-24 — Anti-raid and lockdown (MDY-197)

Branch `feature/automod-rules`.

## Done

- Anti-raid in the `discord_automod` module: join wave, young accounts,
  look-alike profiles; alert, kick or lockdown.
- Lockdown: paused invites and closed channels, restored exactly; lifted by
  hand, by timer, from the dashboard, or by pausing the module.
- `/config` screens, alert cards, actions, five languages,
  `tests/test_antiraid.py`.
- Backend (state + lift route) and dashboard (section + banner) in their own
  repositories, same branch name.
- Doc: [DISCORD_AUTOMOD.md](../features/DISCORD_AUTOMOD.md).

## Files modified

New: `nativeautomod/antiraid.py`, `services/antiraid_service.py`,
`services/discord_automod_actions.py`, `cogs/antiraid.py`,
`utils/antiraid_views.py`, `tests/test_antiraid.py`.

Changed: `modules/discord_automod.py`,
`modules/configs/discord_automod_config.py`, `nativeautomod/rules.py`,
`cogs/module_events.py`, `db/repositories/guilds.py`, `actions/registry.py`,
`utils/persistent_views.py`, `bot.py`, `locales/*.json`.

## Decisions

- Same module as the native AutoMod, as the ticket asks.
- Lockdown reuses `/lock`'s service; channels locked by hand are not touched.
- The state is written before any change, and nothing is announced if Discord
  refused everything.
- No DM above 5 kicked accounts.

## Follow-ups

- Not tried on a real Discord server.
- Join history is in memory.
- No server-log event of its own.
- MDY-197 still lacks the caps, emojis, repeated characters, duplicate message
  and token rules, and per-rule sanctions.
