# 2026-12-24 — Fixed rules of Discord AutoMod (MDY-197 / MDY-228)

Branch `feature/automod-rules`.

## Done

- Message filters Moddy applies itself: flood, duplicates, capitals, emojis,
  repeated characters, tokens, dangerous files.
- Every rule, Discord's included, has an action and its own exemptions.
- `/config` screens, alert card, notice, texts in the 5 locales.
- Backend schema and dashboard updated to match (their own session logs).

## Decisions

- Discord's native timeout setting is replaced by the rule's action; a stored
  `timeout_seconds` is read as a mute.
- Filters run before the other message listeners, so Automod never sanctions
  the same message twice.
- A rule's sanction and an escalation step never stack.

## Files

`nativeautomod/filters.py`, `nativeautomod/rules.py`,
`services/discord_automod_filters.py`, `services/discord_automod_service.py`,
`utils/discord_automod_views.py`, `utils/persistent_views.py`,
`modules/discord_automod.py`, `modules/configs/discord_automod_config.py`,
`cogs/module_events.py`, `locales/`, `tests/test_discord_automod*.py`,
`docs/features/DISCORD_AUTOMOD.md`, `CLAUDE.md`.

## Known limits

- Not tried on a real Discord server.
- Counts and recent messages are in memory: a restart resets them.
