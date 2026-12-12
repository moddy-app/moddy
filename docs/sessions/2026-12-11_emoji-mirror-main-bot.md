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

## Follow-up — wrong module action, Tickets configurable by a shade
- The "pause the AI Detector" card answered a request to activate Tickets:
  Tickets had no shade action, the requester's last message was a bare "oui",
  and the model used the one module tool it had. With the requester fix above,
  the same mistake would have run directly (default confirmation mode
  `critical`, module changes are MEDIUM).
- `services/module_config_actions.py`: `Configurable.always_confirm` now
  defaults to True — every shade change to a module is confirmed by the
  requester; the card names the module. Tickets added to `CONFIGURABLE`.
- `shades/prompt.py` (byte-stable prefix, so the prompt version changes): when
  no tool does exactly what was asked, say so and point to /config; never use
  another tool, above all another module's; "yes" confirms only what was
  proposed.
- `modules/tickets.py`: `TicketsConfig` schema (panels → categories,
  settings), `config_for_schema` = `normalize_config`, `after_config_change`
  (stale panel messages deleted, the rest re-posted). `ModuleBase` gains the
  no-op hook; configure and the undo call it (15 s cap, never fails the action).
- `modules/config_schema.py`: nested keyed lists merge by id inside an entry,
  a nested object (`settings`) merges field by field.
- `actions/runner.py`: pending request parameters are stored exactly
  (`_clean(exact=True)`); before, nesting past 3 levels and texts past 300
  characters were cut, so the click failed with `request_changed` (it also
  hit long welcome messages).
- Tests: `tests/actions/test_module_config_actions.py` (Tickets set-up after
  confirmation, partial patch, real Discord category required, undo takes the
  panel down, stale panels, nested merge, nested texts moderated, long text
  through a card); `run_confirmed` helper in `config_fakes.py`; undo and brain
  tests now click Confirm. Full suite: 6196 passed; failures are the stale
  translate_button test and a timing-flaky perception test that passes alone.
- Not verified live: posting a real ticket panel from a shade on Discord.

## Follow-up — staff commands on the test bot, provider error detail
- On the test application (Noddy) `@Noddy d.jsk` went to the shade: the staff
  prefix was Moddy's hard-coded mention. Where both bots are present, the real
  Moddy answered `@Moddy d.jsk` too. `parse_staff_command` now defaults to the
  running bot's own mention (Moddy in production is unchanged; mini-bots
  already passed theirs). Test: `tests/shades/test_staff_routing.py`.
- Every shade turn has failed with `ProviderError` since 18:58 UTC (before the
  Tickets deploy). The log only gave the class name; `shades/brain.py` now logs
  the HTTP status and the start of the provider's body (warning). Root cause
  not known yet: needs that log line or a direct test call.
- `utils/staff_help_view.py` still prints Moddy's mention in its help text.

## Follow-up — the cause, and a clear error when the provider refuses access
- Cause of the failures since 18:58 UTC (found with `d.jsk` on the test bot):
  Bedrock answers 403 — the key's IAM user has a permissions boundary with an
  explicit deny on `inference-profile/global.anthropic.claude-haiku-5-5`. To
  fix in AWS (the boundary policy), not in the code.
- Failed model calls are now classified (`shades/errors.py::classify`):
  401 / 403 / 404 (and an open circuit right after one) = configuration →
  Components V2 error card (`shades.provider_refused.*`, 5 locales, once per
  channel per 10 min, no provider detail), immediate `shades_errors` card with
  the provider's answer, no typing indicator for 60 s. Everything else keeps
  the in-voice phrase. `TurnResult.error_kind` / `error_detail`;
  `verdicts.error_kind` in `shade_turns`.
- Tests: `tests/shades/test_service_flow.py` (refused access end to end,
  classification, locales); `FakeTechLogger.log_shades_error`.
- Environment "shades" lacks `LOG_WEBHOOK_SHADES_ERRORS`,
  `LOG_WEBHOOK_SHADES_ALERTS` (and `LOG_WEBHOOK_DEFAULT`): those cards go
  nowhere there until they are set.

## Follow-up: Haiku only

- The Bedrock key is restricted to Haiku: `turn` tiers 1-2 and `judge` moved from
  Sonnet 5.5 to Haiku 5.5 in `gateway/llm/catalog.json` (tools + vision kept on
  tiers 1-2, context window 100000). Sonnet values kept in the `_comment`.
- Caveat: the 403 seen earlier denied `inference-profile/global.anthropic.claude-haiku-5-5`
  itself, so the allowed Haiku id must still be confirmed before deploying.

- Redeploy of `bcccb59` (Railway did not pick up the previous push).
- Staff commands typed with the bot's managed role mention (`<@&role>`, offered by Discord
  next to the bot) went to the shade: `staff_content` now reads it as the bot's mention
  (routing, framework dispatcher, legacy sup./com. cogs).
- Found with the Debug export: a turn becomes read-only when another member's message in
  the context scores as an injection (`safety.context_injection`); in Moddev a jailbreak
  test message kept every turn read-only, hence "I can't create roles". Not changed yet.

## Follow-up: an injection costs only its author

- `shades/suspicion.py` + `safety.split_context_injection`: another member's flagged message
  is left out of the context (the turn keeps its tools); its author is read-only for 30 min,
  the shade gets a note saying why and until when; a notice card answers the flagged message
  once (`shades.suspect_notice.*`, 5 locales). A requester whose own message is flagged is
  marked the same way.
- Prompt: "No special rights are known for anyone here" (which made Haiku refuse actions it
  had tools for, echoing its earlier refusals) → the code checks rights, the tools of this
  turn are what counts.
- Debug: `decision.tools` (offered tool names) and `decision.requester_known`.
- `/dev shades reset [guild]` (`d.shades reset`): test-server wipe of blocks, marks,
  counters, refusals, channel rings and conversations.
- Follow-up: notice card wording / TTL to tune after real use; summary text that echoes an
  injection is dropped for that turn too.
