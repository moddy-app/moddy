# 2026-12-21 — `/clean` (MDY-239)

Branch `feature/clean-command` (from `origin/main`). Linear: MDY-239, child of
MDY-182 (Modération — commandes de gestion des salons).

## What was done

- `/clean [amount] [member] [filter]` (French `/nettoyer`): bulk-deletes the
  latest 1..1000 messages of a channel, optionally only a member's, bots',
  messages with links or with attachments.
- Messages older than 14 days are ignored and **reported** (how many the
  command could not reach); the answer gives the real number deleted.
- Moderator needs *Manage Messages* in the channel, Moddy needs *Manage
  Messages* + *Read Message History* there; all gaps reported at once.
- One Components V2 answer card in Moddy's blue (`COLORS["primary"]`), warning
  colour only when Discord refused part of the deletion, ephemeral.
- Command localized in the 32 Discord locales (name, description, parameters,
  filter choices); answer texts in the 5 locale files.

## Files

- New: `channelmod/__init__.py`, `channelmod/clean.py`,
  `services/channel_clean_service.py`, `utils/clean_views.py`,
  `cogs/channel_moderation.py`, `tests/test_channel_clean.py`,
  `docs/features/CHANNEL_MODERATION.md`.
- Edited: `locales/{fr,en-US,es-ES,pt-BR,de}.json` (`commands.clean.*`),
  `locales/commands/*.json` (32), `CLAUDE.md`.

## Decisions and why

- **Amount = messages deleted, not messages read.** With a filter, "delete 20
  of X's messages" is what a moderator means; the walk is capped
  (`SCAN_LIMIT` 3000) so a strict filter stays cheap.
- **No deletion past 14 days**, not even one by one: it is slow, rate-limited
  and surprising. The old messages are counted instead (only those still
  needed to reach the amount).
- **10-minute safety margin** on the 14-day edge, so a message crossing it while
  the command runs cannot make the whole bulk request fail.
- **Pins are kept** (and counted in a dim note).
- **Logs**: nothing new. The gateway's bulk-delete event already becomes one
  server-log entry (channel, count, transcript); the audit-log reason names the
  moderator (`/nettoyer by <name> (<id>)`, server language).
- Ephemeral answer so the cleaned channel does not get a message to clean.
- Choice values are prefixed (`clean_*`) because the localization `choices`
  table is shared by every command.
- New cog `cogs/channel_moderation.py` rather than growing the 1300-line
  `moderation_commands.py`; `/lock`, `/unlock`, `/slowmode` will join it.

## Verified

- `tests/test_channel_clean.py` (rules, walk + chunked deletion with fakes,
  card in 5 locales, permission gates, i18n + 32 command locales) and
  `tests/test_command_localizations.py` pass.
- Full suite: 4702 passed, 3 failed — `test_tools_media::test_ffmpeg_command_is_locked_down`
  and `test_translate_button::…test_runs_where_nothing_is_stored_and_can_be_paused`
  already fail on `main`, and `test_tools_web::test_link_check_updates_the_card_as_providers_answer`
  is flaky.

## Follow-ups

- Not run against real Discord yet (needs the command synced: restart the bot).
- Not an `@action` yet (see the doc, "Not done").
- `/lock`, `/unlock` and `/slowmode` (MDY-182 siblings) are separate issues.
