# Ghost "Guild Left" card at every restart

## What was done
- `TechLogger.log_guild_remove` skips a guild that is unavailable and has no name.

## Why
Discord still listed guild `1583861624119238748` in READY for the Bump Reminder app, then sent
`GUILD_DELETE` for it. discord.py turns that into `on_guild_remove` at each new session, so every
deployment of the Minibots service posted the same empty card (4 cards, 4 deployments on 2026-12-26).

## Files modified
- `utils/tech_logger.py`, `tests/test_tech_logger_guild_remove.py`, `docs/infra/TECHNICAL_LOGS.md`

## Decisions
- Only the card is skipped: presence and module cleanup still run (harmless when repeated).
- A guild that was available, then hit an outage, keeps its name and is still logged.

## Known limit
- A guild down since the bot started and really left before coming back gets no card (console line only).
- `cogs/stats_events.py` (Moddy only) would count a ghost guild as a leave at each restart; not
  observed, left unchanged.
