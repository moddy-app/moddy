# Server logs: page arrows under the checklist

## What was done
- `/config` → Logs → a category with more than 25 events: the previous / next page buttons
  moved from the bottom row to right under the checklist, inside the container.
- Arrows only, no text (`buttons.prev` / `buttons.next` removed from the 5 locales), with the
  bot's `BACK` / `NEXT` icons instead of `left` / `right` from the logs set.
- Each arrow is disabled at its end of the list (it used to wrap around).

## Files modified
`modules/configs/logs_config.py`, `locales/*.json`, `tests/test_logs.py`, `docs/features/LOGS.md`.

## Decisions
- The page number stays in the section title ("Logged events (1/2)"), so there is no `1/2`
  button between the arrows: the owner asked for arrows only.
- The `custom_id`s are unchanged: panels already posted keep working.
