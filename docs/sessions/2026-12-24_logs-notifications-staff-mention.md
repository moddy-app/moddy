# Railway logs, subscription DMs, staff mention, cleanup

## What was done
- **Railway logs**: `utils/console_logging.py` writes one JSON line per record on stdout
  (level, message with its traceback, searchable keys). Used by `main.py` and
  `minibots/main.py`. `cogs/console_logger.py` used to replace the handlers at boot
  (warnings on stderr = shown as errors, ANSI codes, one entry per traceback line): it now
  only adds its Discord copy. uvicorn goes through the same logger; successful health checks
  are dropped. Error logs carry `error_code`, `command`, `guild_id`, `user_id`.
- **Staff commands** answer the mention of the bot that runs them, no longer a hardcoded
  Moddy id: a test bot answers `@TestBot d.…` and ignores `@Moddy d.…`.
- **Subscription DMs** moved from `bot.py` to `services/subscription_notifier.py`: recorded
  notifications, translated in 5 languages. The join refusal is a recorded official notice.
- 54 Brocoli texts added in es-ES, pt-BR, de; the 5 locales have the same keys.
- Fixed: undefined `logger` in `main.py::_wait_for_service`; stale translate-button test.
- Removed: `utils/staff_help_view.py`, `utils/embeds.py` (+ its test), `i18n.get_embed`, four
  unused requirements (APScheduler, colorlog, python-dotenv, python-multipart), `.idea/`.
- `.env.example` lists every variable; CONTRIBUTING says how to load `.env` (nothing ever did).
- CI: `.github/workflows/tests.yml` (tests + `make eval` on Python 3.11).

## Decisions
- Discord ids are logged as text: the explorer would round them.
- There is no interaction behind a subscription DM: the language is the one forced in
  `/preferences`, English otherwise.

## Follow-ups
- About 190 unused imports, the very large files (`automod_ai.py`, `bot.py`, `db/base.py`) and
  the legacy `sup.` / `com.` staff cogs are left alone while many pull requests are open.

## Rank and absence icons

`military_tech` and `event_busy` uploaded by the owner and wired in (rank and absence screens).
