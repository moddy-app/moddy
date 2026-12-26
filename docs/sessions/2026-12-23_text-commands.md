# 2026-12-23 — Text commands (MDY-190)

## What was done

- Every slash command also exists as a text command, from its one declaration:
  `actions/adapters/text/`, `moddy/app_commands.py`. Guide:
  [TEXT_COMMANDS.md](../guides/TEXT_COMMANDS.md).
- `/help`, `!help`, `!aide`, built from the same declarations.
- `/ban`, `/kick`, `/mute`, `/warn` take `reason` (and `duration` for ban and
  mute). One shared path (`Sanctioner`) replaces four copies.
- `/clear` typed as text starts above its own line and removes it.
- Prefix: validation, 10 min cache, `prefix_updated` event on `moddy:bot`.
- i18n (5 locales + 32 command locales), tests, docs.

## Decisions

- Adapter over the slash callbacks rather than `hybrid_command`: comparison in
  the guide.
- A form or a private answer needs a click ("Open"), which re-runs the command
  with a real interaction instead of keeping state.
- An unknown command is never answered: `!` is shared with other bots.
- `/webhook` stays slash only: its option is a secret URL.

## Known issues / follow-ups

- Backend (read / write the prefix) and dashboard setting: not done, other
  repositories. Until then every server uses `DEFAULT_PREFIX`.
- A server where another bot also answers `!ban` gets both.
- `unban`, `unmute`, `unwarn`, `note`, `case` do not exist in slash either.
- Not tried on a live Discord server.
- `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  failed before this work and still does.
