# 2026-12-11 — Moddy's emojis under another bot application (EMOJI_MIRROR)

## What was done
- The `shades` branch is to be deployed with another bot's token. Moddy's icons
  are application emojis of the Moddy app, so another application shows them
  as raw text. The mini-bots already solve this (`minibots/emojis.py`); the
  main bot now reuses it behind `EMOJI_MIRROR=1`:
  - `minibots/emojis.py`: process-wide fallback map (`set_process_map`), used
    when no client context set its own; `suspend()` now sets an empty map
    (not `None`) so it still means "Moddy's own ids"; `mirror_enabled()`;
    `sync_application_emojis(..., app_key=)` (Redis hash of sources).
  - `bot.py`: `_install_emoji_mirror()` right after the icon theme install
    (swap wraps outside the theme), again on the first `on_ready` if the
    database was down; `_sync_emoji_mirror()` spawned once on the first
    `on_ready` (key `minibots:emojis:mirror:<application id>`), result logged.
- Fix: `gateway/config.py` imported `hardlimit` lazily inside a function; the
  hardening test that loads the gateway package under another name failed
  (`No module named 'gateway_real'`). The import is now at the top.

## Files
`minibots/emojis.py`, `bot.py`, `gateway/config.py`, `tests/test_minibots.py`,
`docs/features/MINIBOTS.md`, `docs/infra/RAILWAY.md`.

## Known issues / follow-ups
- Not tried against Discord: the copy logic is the mini-bots' one (in
  production), the wiring in `bot.py` is new.
- First start uploads ~370 emojis (a few minutes); until then icons show as text.
- Technical webhook logs keep Moddy's ids (`suspend()`), as for mini-bots: under
  a test bot whose tech-log webhooks are not Moddy's, those icons may show as text.
- The name "Moddy" in texts is not rebranded (the mini-bots' `branding` is not wired).
- Pre-existing failures, untouched: `tests/test_translate_button.py::TestDefaultEnabled`
  (module made opt-in in #426, test not updated), `tests/shades/test_ram_budget.py`.
