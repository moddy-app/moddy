# 2026-12-23 — Discord's native AutoMod (MDY-228)

Branch `feature/automod-rules`, from `feature/temp-bans`.

## Done

- New module `discord_automod`: eight protections written into Discord's
  AutoMod, `/config` screens, exemptions, alert channel, escalating sanctions.
- Actions and `CONFIG_SCHEMA`, five languages, `tests/test_discord_automod.py`.
- Doc: [DISCORD_AUTOMOD.md](../features/DISCORD_AUTOMOD.md).

## Files modified

New: `nativeautomod/`, `modules/discord_automod.py`,
`modules/configs/discord_automod_config.py`,
`services/discord_automod_service.py`, `tests/test_discord_automod.py`.

Additions only: `cogs/config.py`, `cogs/module_events.py`,
`utils/persistent_views.py`, `services/module_config_actions.py`,
`locales/*.json`, `tests/actions/test_module_config_actions.py`, `CLAUDE.md`.

## Decisions

- Separate from `automod_ai`, which is untouched.
- Moddy only edits or deletes rules it created; it never frees a slot by
  removing someone else's.
- The scam list leaves out `discordapp.net`, Discord's own CDN.

## Follow-ups

- Not tried against Discord itself: whether it accepts the regex patterns
  (`(?i)`, `\b`) and how allow lists interact with them.
- The escalation count is in memory.
- Anti-raid / lockdown is not built.
- Backend (MDY-229) and dashboard (MDY-230) are separate.

## Tests

Full suite: 5598 passed; 4 failures that predate this work
(`test_message_preview`, `test_tools_media`, `test_tools_web`,
`test_translate_button`).
