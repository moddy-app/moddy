# Server logs: forum posts created up front

## What was done
- Choosing a forum in `/config` → Logs (or from the dashboard) creates the post of every
  category bound to it right away, in the background, instead of one by one with the first logs.
- Same when a paused module is resumed. Existing posts are reused, never duplicated.
- The "created by the first log" wording is gone from the panel (5 locales) and the docs.

## Files modified
`modules/logs.py`, `modules/configs/logs_config.py`, `core/serverlogs/forum.py`,
`locales/*.json`, `tests/test_logs_forum.py`, `docs/features/LOGS.md`, `docs/infra/DATABASE.md`.

## Decisions
- Only bound categories get a post: the others log nothing.
- Creation by the next log stays as the fallback (refused creation, deleted post).
