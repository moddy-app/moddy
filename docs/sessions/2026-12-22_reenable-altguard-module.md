# 2026-12-22 — Re-enable AltGuard on Moddy

## What was done

Lifted the forced pause set on 2026-12-15
([2026-12-15_disable-altguard-module.md](2026-12-15_disable-altguard-module.md)),
as requested. AltGuard runs on Moddy again, next to the mini-bot.

- `modules/module_manager.py`: `FORCED_PAUSE_BY_APP` is empty.
- `tests/test_altguard_suspended.py` sets the pause itself, so the mechanism
  stays covered; one new test checks a lifted pause resumes the stored state.
- `tests/test_altguard.py`, `tests/test_altguard_minibot.py`: the fixtures
  emptying `FORCED_PAUSE_BY_APP` are gone, they now run on the real value.
- `docs/features/ALTGUARD.md`: status note.

## Decisions

- The mechanism (pause set, notice, texts, refusals) is kept for reuse.
- No data migration: the stored `state` was never changed, so each server
  resumes as it was (a server that had paused AltGuard itself stays paused).

## Known issues / follow-ups

- Takes effect when the bot restarts on the new code.
- Members who joined a Moddy-run gate during the pause were never gated and
  get no role retroactively. `/altguard verify` handles them one by one.
