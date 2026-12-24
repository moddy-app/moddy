# Text moderation commands (`!`)

## Done

- Prefix moderation commands modelled on the "Manage" bot, with Moddy's
  design: sanctions and lifts, case browsing, comments and proofs, `!clear`,
  `!lock`, `!unlock`, `!slowmode`, `!help`. See
  [TEXT_COMMANDS.md](../features/TEXT_COMMANDS.md).
- Branch `feature/text-commands`, on top of `feature/clean-command` (it holds
  that branch's commits until it is merged).

## Fixed after the first try on Discord

- Every command but `!help` failed: discord.py parsed `ctx` as typed input
  (nested callback without a class-like `__qualname__`), and the error card
  came out in English.
- `cogs/error_handler.py`: error cards of text commands now use the server
  language instead of `en-US`.
- `!help` redrawn with collapsible sections.
- Every answer now uses the card of the matching slash command; the
  confirmation of `/ban` `/kick` `/mute` `/warn` moved to
  `utils/sanction_cards.py`, shared by both.

## Files

- New: `cogs/text_moderation.py`, `textcmd/`, `services/moderation_actions.py`,
  `services/channel_actions.py`, `services/sanction_service.py`,
  `actions/adapters/prefix.py`, `utils/text_moderation_views.py`,
  `tests/test_text_moderation.py`.
- Changed: `actions/spec.py` (surface `prefix`), `actions/registry.py`,
  `cogs/moderation_commands.py` (the modal uses `sanction_service`),
  `cogs/case_sync.py` (skip Moddy's own unban / timeout removal),
  `db/repositories/moderation.py` (moderator filter, remove proofs),
  `utils/cases_views.py` (moderator filter, permission check after a restart),
  `services/channel_clean_service.py` (`before`), the 5 locale files,
  `tests/actions/test_spec_registry.py`.

## Decisions

- Always on; the Discord permission is the gate (no `/config` toggle).
- `moderation.*` actions are human only. The test that forbade the whole
  `moderation` family now forbids the shade surface on it.
- No DM when a sanction is lifted.

## Known issues / follow-ups

- As before this change, a sanction's case is recorded before the Discord
  call: if Discord refuses, the case stays (the answer says the action failed).
- The slash sanction commands do not go through actions yet (MDY-210).
- The prefix cannot be changed from the UI (MDY-211 / MDY-212).
- Not tried on a real server.
- Tests: 3 failures already there before (`test_tools_media`,
  `test_tools_web`, `test_translate_button`).
