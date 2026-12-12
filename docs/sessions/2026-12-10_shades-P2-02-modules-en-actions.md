# Session: Shades P2-02 — modules as actions (first wave)

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (the brief asks for Sonnet; this side
session ran on Opus), started from the session that runs the Shades sessions
in order. No sub-agents.
**Brief:** [docs/features/shades/sessions/P2-02-modules-en-actions.md](../features/shades/sessions/P2-02-modules-en-actions.md)
**Branch:** `shades`

## Summary

Reminders, voice transcription, translation and tickets are now actions,
declared once next to their service. Their slash commands, context menus,
buttons and forms run them through the same runner as a shade, and answer
**exactly as before**: the command still renders its own card, from
`ActionResult.native` (the raw object) or the refusal's reason (the module's
own i18n key). A shade can now say "remind me tomorrow at 9 to call Paul",
"translate that into English" (in reply to a message) and "open me a ticket".

Ten actions:

| Action | Risk | Wired surfaces |
|---|---|---|
| `reminders.create` | LOW, DMs, private | `/reminder-add`, `/reminders` → *Add* form |
| `reminders.list` | READ, DMs, private | `/reminders` |
| `reminders.delete` | LOW, DMs, private | `/reminders` → *Delete* menu |
| `transcription.transcribe` | LOW, DMs, private | *Transcribe* menu (audio), module button |
| `translate.text` | LOW, DMs, private | `/translate` |
| `translate.message` | LOW, DMs, private | *Translate* menu |
| `tickets.open` | MEDIUM, module `tickets` | panel buttons and menu |
| `tickets.close` | HIGH, always confirmed | `/ticket close`, close button, closure suggestion (`close_and_offer_rating`) |
| `tickets.add_participant` | HIGH | `/ticket add` |
| `tickets.claim` | MEDIUM | `/ticket claim` |

To keep the human behaviour unchanged, the contract got a few **additive**
fields. Each one has a default that keeps every existing action as it was:

- `ActionSpec.guild_only` (default True). `/reminder-add`, `/translate` and
  *Transcribe* work in DMs and user-installed contexts. The Guard used to
  refuse every action without a guild. `register()` accepts `False` only
  for a personal action: no module, no permission, no target, at most `LOW`.
- `ActionSpec.private_content`. These actions carry someone's own words, so
  `action_runs` keeps the length of each text (`"[14 chars]"`), never the
  text. Before P2-02, every human `/translate` would have written its text
  to a table with no retention.
- `ActionSpec.always_offer`. With 16 actions, `select_relevant` (8 tools) could
  push out `shades.react` and `shades.block_user`. These two are now always
  offered.
- `ActionContext.locale` (the requester's Discord locale, used for the
  timezone and the default target language) and `ActionContext.reply_to_id`
  ("translate / transcribe *this*").
- `ActionResult.native`: the raw object for the calling surface. It is never
  stored and never shown to the model.
- `actions.adapters.slash.run_interaction(interaction, action_id, *, extras=None, **params)`.
  It runs the same runner as `run_from_interaction`, but sends no answer.
  `reason_text(result, locale)` gives the refusal text.

**Bug fixed in the P2-01 runner.** `always_confirm` added a confirmation
whatever the surface. The documented rule is "never for a human in a slash
command". It never showed before, because no real action declared it.
`tickets.close` is the first one, and humans got `confirmation_unavailable`.
It now applies to the shade surface only (`policy.guarded`).

## Files

- `actions/spec.py`:
  - `ActionSpec`: `guild_only`, `private_content`, `always_offer`;
  - `ActionContext`: `locale`, `reply_to_id`;
  - `ActionResult`: `native`.
- `actions/registry.py`:
  - `action()` takes the 3 new kwargs, and `register` checks `guild_only`;
  - `select_relevant` puts the pinned actions first;
  - `ACTION_MODULES` lists the 4 new modules.
- `actions/guard.py`: `guild_only` refusal only when `spec.guild_only`.
- `actions/runner.py`:
  - `_redact` and `private_content` in `_audit`;
  - `always_confirm` now applies to shades only (the bug fix above).
- `actions/adapters/slash.py`:
  - new `run_interaction` and `reason_text`;
  - `context_from_interaction` sets `locale`, and a modal submit counts as `button`.
- `actions/__init__.py`: exports `run_interaction`.
- **New** `services/reminder_actions.py`, `services/transcription_actions.py`,
  `services/translate_actions.py` (also `target_message(ctx, message_id)`),
  `services/ticket_actions.py`.
- `cogs/reminder.py`:
  - `/reminder-add`, `/reminders`, `ReminderAddModal` and
    `ReminderSelectForDelete` run the actions;
  - new `_action_error` (the expected error, as before).
- `cogs/translate.py`: `_perform_translation` runs `translate.text` or
  `translate.message`. The loading message is posted by `before_call`.
- `cogs/voice_transcription.py`: the audio branch of the menu runs the action.
- `utils/transcription_views.py`: `TranscribeButton.callback` runs the action.
- `utils/ticket_views.py`:
  - `_open_from_panel`, `close_and_offer_rating` and `run_claim(force=True)`
    run the actions;
  - new `as_ticket_error(result)`.
- `cogs/tickets.py`: `_participant_action(add=True)`.
- `services/shades_service.py`: the turn's `ActionContext` gets `locale`
  and `reply_to_id`.
- `shades/native_actions.py`: `always_offer=True` on `shades.react` and
  `shades.block_user`.
- `locales/{fr,en-US,es-ES,pt-BR,de}.json`:
  - `actions.<module>.<verb>.description` for the 10 actions;
  - `actions.reasons.ticket_category_needed`.
- Tests:
  - **new** `tests/actions/test_module_actions.py` (52) and
    `tests/shades/test_brain_module_actions.py` (4);
  - `tests/shades/test_brain_actions.py`: 2 eval-only test actions get
    `always_offer=True` (see below).
- Docs:
  - `CLAUDE.md`, `docs/guides/ACTIONS.md`;
  - `docs/features/TICKETS.md`, `VOICE_TRANSCRIPTION.md`, `TRANSLATE_BUTTON.md`;
  - `docs/infra/DATABASE.md`, `docs/integration/SHADES_INTEGRATION.md`;
  - `PLAN.md` §6.5 (progress) and §19 q23;
  - the shades README table, and the "Précisions" of P2-03 and P2-21.

## Decisions (most restrictive reading, PLAN §19 q23)

- **Risks.**
  - `tickets.close` is `HIGH` and `always_confirm`: the channel is deleted
    by default, which is irreversible.
  - `tickets.add_participant` is `HIGH`: the person can read the whole
    ticket.
  - `tickets.open` and `tickets.claim` are `MEDIUM`.
  - Reminders, translation and transcription are `LOW`; the reminder list
    is `READ`.
- **No Discord permission is declared on the ticket actions.**
  - The service already checks the bot's permissions where Discord checks
    them (the category overwrites), and ticket rights are the module's
    per-role permissions.
  - A guild-wide `manage_channels` would be stricter than Discord (rule 12)
    and would change the human answers.
- **`tickets.close`, `add_participant` and `claim` have `module=None`.**
  Moddy staff tickets exist without the module, and `/ticket` already
  served them.
- **No `targets` on `add_participant`.**
  - The Guard's hierarchy check (never the owner, the target must be below
    the requester) would refuse what `/ticket add` allows, and adding
    someone is not acting against them.
  - The origin check (§8.4 e) runs in the handler instead: a target found
    only in someone else's words → `foreign_param`, `manipulation=True`.
    This is a refusal, not a confirmation: the more restrictive choice.
- **Transcription and translation have `module=None`**, like the context
  menus, which work everywhere. The service keeps the module's rules: caps,
  throttle, gateway quotas.
- **One designated message only**: the one given by the surface, an id in
  the current channel, or the replied-to message. It is never fetched from
  another channel.
- **What the model receives.** Translated or transcribed text is cut to
  1200 characters, so it fits the 1500-character tool result.
- **No ticket read action**: the brief did not list one, so `sensitivity`
  stays unused in this wave.
- **Reminder deleted twice.** `reminders.delete` on a reminder that is
  already gone answers "not found". The menu used to say "deleted" whatever
  the database did (rule 13: never confirm what did not happen). This is
  the only visible change for humans, in a race.
- **Unexpected errors.** An unexpected error inside a migrated command used
  to reach the global error handler. It is now contained by the runner
  (`failed` / `internal`, logged) and shown as the command's usual error
  card.
- **Human runs are audited.** Human commands now write one `action_runs`
  row per call, which is what P1-08 intended. Retention of that table is
  still open (q20).

## Tests

- `.venv/bin/python -m pytest -q`: **5244 passed**, 2 skipped, **1 failed**.
  The failure is `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
  It also fails on `origin/shades` before this session, and is unrelated.
- `.venv/bin/python -m pytest tests/test_persistent_views.py -q`: 546 passed.
  No `custom_id` and no view changed.
- The existing tests of the four features pass **unchanged**.
- One existing test file was adjusted:
  - `tests/shades/test_brain_actions.py`: two eval-only actions,
    `tests.kick` and `tests.poke`, get `always_offer=True`;
  - **why**: there are now more than 8 actions, so a keyword-less test
    action was no longer among the 8 tools offered;
  - those tests are about the judge and the confirmation, not about which
    tools are selected.

## §7 checklist

- [x] "Moddy, rappelle-moi demain à 9 h d'appeler Paul", "traduis ça en
      anglais", "ouvre-moi un ticket" work through the shade.
      `tests/shades/test_brain_module_actions.py`: `test_remind_me_tomorrow_at_nine`
      (09:00 Europe/Paris tomorrow, the text not in the audit),
      `test_translate_that_into_english` (the replied-to message, fetched in
      this channel), `test_open_me_a_ticket`, and no ticket tool without the
      module.
- [x] Human commands behave exactly as before.
  - The existing tests of the four features pass unchanged: `test_tickets.py`,
    `test_ticket_*.py`, `test_transcription.py`, the hardening suites.
  - Each surface still builds the same cards: the tickets
    `send_error` / `send_success`, `render_error_card`, `TranslateView`,
    `RemindersManageView`. The loading messages and the
    answer-before-delete hook are kept.
  - `test_reminder_add_really_runs_the_action` and
    `test_a_refused_reminder_is_answered_privately_as_before`.
  - Exceptions: the two listed in "Decisions" (a reminder deleted twice,
    and unexpected errors now contained by the runner).
- [x] `python3 -m pytest -q` and `tests/test_persistent_views.py` are green,
      apart from the known unrelated failure.
- [x] Every migrated command goes through the runner:
      `test_every_migrated_command_names_its_action` (12 surfaces) and
      `test_every_migrated_action_has_a_surface`.
- [x] Rights and result are identical between the slash and shade surfaces
      for each action (`test_*_is_the_same_from_*`).
- [x] A Discord refusal is never reported as done:
      `test_discord_refusing_the_channel_is_failed_never_done` and
      `test_deepl_down_is_failed_never_ok`. A refused transcription spends
      nothing and posts nothing.
- [x] `describe_key` in the 5 locales:
      `test_every_action_has_a_description_in_the_five_locales`.

## Known issues / follow-ups

- **A shade closing a ticket.** On a confirmed `tickets.close`, the channel
  is usually deleted, so the shade's answer and the updated confirmation
  card have nowhere to go. Both failures are caught. It would read better if
  the shade answered before the deletion: P2-04 or P2-10.
- **Not migrated** (handoff, in order):
  1. the **Claim** toggle button (`toggle_claim`) and `/ticket unclaim`;
  2. the other `/ticket` subcommands (reopen, close-request, escalate,
     move, rename, remove, participants, staff-thread, info, stats);
  3. the re-translate menu of the `/translate` card (it calls DeepL with no
     rate limit, as before);
  4. the **translate button** module (a burst of several messages, its own
     click limit);
  5. the reminder *Edit* form;
  6. OCR (*Transcribe* menu on an image, `/ocr`);
  7. the tools (`/define`, `/dns`…).

  Then module configuration (P2-03), cases and moderation (P2-05), and the
  rest.
- **Difficulties found for the next waves:**
  - flows that answer with a modal first (`/ticket rename` without a name,
    `/ticket participants`);
  - multi-message flows (the translate button);
  - commands whose rules live in a cog rather than a service: the
    translate rate limit is on the `Translate` cog, and the handler reaches
    it through `bot.get_cog`. Moving it into a service is worth doing at
    the next wave.
- `actions.reasons` for the model: the reminder messages start with a
  custom emoji (`<:undone:…>`), and the model reads them as they are.
- **Icons**: none added, none missing.

## API exposée

- **`actions/spec.py`:**
  - `ActionSpec(..., guild_only=True, private_content=False, always_offer=False)`;
  - `ActionContext(..., locale=None, reply_to_id=None)`;
  - `ActionResult(..., native=None)`.
- **`actions/registry.py`:**
  - `action(id, *, ..., always_confirm=False, guild_only=True, private_content=False, always_offer=False)`;
  - `register` raises `ValueError` for `guild_only=False` combined with a
    module, a permission, a target or a risk above `LOW`;
  - `select_relevant(specs, message, k)`: `always_offer` actions first, then
    keyword hits, then the rest.
- **`actions/adapters/slash.py`:**
  - `await run_interaction(interaction, action_id, *, extras=None, **params) -> ActionResult`
    sends no answer and drops `None` parameters;
  - `reason_text(result, locale, *, ticks=False) -> str`;
  - `context_from_interaction(interaction)` now sets `locale`.
  `actions.run_interaction` is the same function.
- **Handler hooks (`ctx.extras`):**
  - `"message"`: the `discord.Message` the surface holds;
  - `"target"`: the resolved member or role;
  - `"service"`: the `TicketService` the surface holds;
  - `"before_call"`: `async () -> None`, run after the local checks and
    before the paid call (translate, transcribe);
  - `"before_delete"`: the ticket closure hook.
- **`services/reminder_actions.py`:**
  - `MAX_REMINDERS = 50` and `refused(code)` (key `commands.reminder.errors.<code>`);
  - params `CreateReminderParams(message, time, send_here=False)` and
    `DeleteReminderParams(reminder_id)`;
  - `reminders.list` returns `data = {"count", "reminders": [{id, message ≤200, remind_at, delivery}] ≤25}`
    and `native = rows`.
- **`services/translate_actions.py`:**
  - `Target` (the 25 DeepL codes of `/translate`) and `TEXT_MAX = 3000`;
  - params `TranslateTextParams(text, to=None)` and
    `TranslateMessageParams(message_id=None, to=None)`;
  - `await target_message(ctx, message_id)` returns `extras["message"]`,
    else `ctx.channel.fetch_message(message_id or ctx.reply_to_id)`, else None;
  - `native = {"original", "text", "source", "target"}`.
- **`services/transcription_actions.py`:**
  - params `TranscribeParams(message_id=None)`;
  - `native` is a `TranscriptionResult` on success, a `TranscriptionError`
    otherwise;
  - the reason is `transcription.errors.<code>`.
- **`services/ticket_actions.py`:**
  - params `OpenTicketParams(category=None)` (`"panel:category"` or an
    exact name), `CloseTicketParams(reason=None)`,
    `AddParticipantParams(target)`, `NoParams` for claim;
  - `ticket_refusal(exc)`: a `TicketError` → refusal with `exc.key` and
    `exc.params`, `native = exc`;
  - `tickets.open` returns `native` = the channel, and
    `done = {"channel_id", "category"}`.
- **`utils/ticket_views.py`:** `as_ticket_error(result) -> TicketError`
  (the native error, or the runner's reason wrapped in one).
- **New i18n keys:**
  - `actions.reminders|transcription|translate|tickets.<verb>.description`;
  - `actions.reasons.ticket_category_needed`.
- **Traps:**
  - A command that answers with a loading message must not defer before
    `run_interaction`. Pass a `before_call` hook and test
    `interaction.response.is_done()` afterwards.
  - Pydantic `max_length` changes the refusal: the runner returns
    `invalid_params` before the handler runs. Where a command had its own
    message (translate's `too_long`), the limit stays in the handler.
  - With more than 8 actions, a test action without keywords is not
    offered: give it `always_offer=True`.
  - `ActionResult.done` is cleared on anything that is not `ok`. Use
    `native` for an error object.
