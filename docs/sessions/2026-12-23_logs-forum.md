# Server logs in a forum channel (MDY-189 / MDY-207)

## Summary
A log category can be sent to a forum. Moddy creates one post per category at the
first log, reuses it, and replaces it when it was deleted.

## Changes Made
- `serverlogs/forum.py`: `ForumPost`, `ForumPosts` (find, create, remember), opening message.
- `db/repositories/log_forum_posts.py` + table `log_forum_posts` in `db/base.py`.
- `serverlogs/dispatcher.py`, `serverlogs/service.py`: queues keyed by destination.
- `modules/logs.py`: `destinations_for`, `is_log_post`, forum permissions, media channels refused.
- `modules/configs/logs_config.py` + 5 locales: forums in both selects, help texts.
- `utils/bot_permissions.py`: `WRITE_IN_POSTS`, "Create Posts" wording in forums.
- `devtools/preview`: `--name forum:ID=NAME`.

## Decisions & Rationale
- **Post ids in a table**, not in the module config: `/config` and the dashboard
  rewrite that config as a whole.
- **Plain text opening message**: it is what the forum list shows under the title.
- **No emoji in post names**: custom ones are not drawn there, Unicode ones are
  forbidden by CLAUDE.md rule 3.
- **No `CONFIG_SCHEMA`** for the logs: `tests/actions` keeps them out of the
  config actions on purpose.

## Checks
- Full test suite; repository and table run against PostgreSQL 16. Never run on Discord.
- `test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  already failed before this work.

## Known Issues / follow-ups
- Backend (MDY-208) and dashboard (MDY-209) still have to accept forums.

## Follow-up: "Enable all" / "Disable all"
- `DONE` / `UNDONE` (check, cross) instead of the logs icons; no permanent green.
- The button that would change nothing is disabled.
