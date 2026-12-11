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

## Follow-up — Shades on Claude through Bedrock
- `gateway/llm/catalog.json`: roles moved to Bedrock (Sonnet 5.5 for turn tiers
  1-2 + judge, Haiku 5.5 for the rest; moderation stays on OpenAI). Prices =
  list + 10 %, unverified on the AWS page (its tables did not load).
- `gateway/llm/bedrock_wire.py`: per-model rules (no temperature, no forced
  tool choice on Sonnet 5.5, thinking off / between_tools so short caps are
  not eaten by thinking tokens). Tests in `test_bedrock_contract.py`.
- `tests/shades/test_credits.py`: the cap test derived its caps from the old
  OpenAI prices; caps now computed from the catalogue's worst case.
- Railway (`shades` environment, MODDY service): `LLM_HARD_LIMIT_USD_PER_DAY=20`,
  `SHADES_BUDGET_GLOBAL_MICROS=15000000`, `EMOJI_MIRROR=1` (skipDeploys).
  Missing: `DISCORD_TOKEN`, `BEDROCK_API_KEY`.
- Not verified against a real Bedrock call: that Converse accepts
  `additionalModelRequestFields.thinking` with these values on the 5.5 models.

## Follow-up — the owner's own order became an approval request
- Seen live on the test bot: the server owner asked the shade for a module
  change and got an approval card, then "You cannot approve your own request".
- Cause: `services/shades_service.py` read the requester with
  `guild.get_member`, which misses without the startup member chunk
  (`MemberCacheFlags(joined=True)`): no member → the Guard saw no permission →
  delegation path. Fix: `_resolve_requester` (cache, then one `fetch_member`)
  at the start of `_turn`, bound in a ContextVar; every requester lookup of
  the turn goes through `_member`. Test: `tests/shades/test_requester_lookup.py`.
- `actions/runner.py`: the requester may now approve their own card when they
  pass the full Guard themselves (no approver role needed: they could run it
  directly). Without the rights it is still refused (`self_approval`).
- Also seen: the shade spoke about the Tickets module while the card asked to
  pause the AI Detector — the model picked the wrong action. Not investigated
  further (needs the turn's trace).
