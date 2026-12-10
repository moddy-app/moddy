# Session: Shades P2-01 — isolated judge, confirmation, delegation

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (as the brief asks), side session handed
off from the session doing the Datadog work in the same folder. No
sub-agents.
**Brief:** [docs/features/shades/sessions/P2-01-juge-confirmation-delegation.md](../features/shades/sessions/P2-01-juge-confirmation-delegation.md)
**Branch:** `shades` (committed locally, **not pushed**: user instruction)

## Summary

A shade may now be offered actions up to `CRITICAL`. Anything sensitive
passes three locks:

1. **The isolated judge** (`actions/judge.py`, role `judge`). It reads only
   the requester's own words, the message they replied to, the action with
   its resolved parameters, and who asks. It never sees the channel, the
   memory or the shade's opinion. It is fail-closed: no model, a timeout, an
   error or an unreadable answer means `judge_unavailable`, and nothing runs.
2. **The server's confirmation policy** (`actions/policy.py`):
   - `never`;
   - `critical` (the default);
   - `selected` (a list of actions);
   - `always`.

   On top of that:
   - an action can declare `always_confirm=True`;
   - a target taken from someone else's message asks the requester to
     confirm, instead of the P1-08 refusal;
   - a judge "confirm" also gives a card.
3. **Delegation** (§7.7). A requester who lacks the permissions gets an
   approval request card. Someone with the rights can approve or refuse it
   in two ways:
   - by button;
   - by **replying** in plain words. The reply is checked by
     `judge.judge_approval`, which sees the request summary and that reply
     only.

   The approver passes the full Guard as if they had asked. The action then
   runs in their name, and the Discord audit reason reads
   "Requested by A, approved by B, via moddy".

Every pending request is an `action_runs` row:

- it is written synchronously, with status `pending_confirmation` or
  `pending_approval`, `expires_at` and `params_hash`;
- the card carries the run id only;
- each click re-reads the row and checks expiry, the hash and the Guard;
- it then claims the row atomically (`→ running`) and closes it as `ok`,
  `failed`, `cancelled`, `denied` or `expired`.

Sensitive shade actions are also limited to 5 per member per 10 minutes
(Redis, fail-closed).

`/config` → Shades gets three selects: confirmation mode, judge threshold,
delegation on/off. Server logs get four events: `action_confirmed`,
`approval_requested`, `approval_granted` and `approval_denied`.

No real `HIGH` / `CRITICAL` action exists yet (P2-02 to P2-05). The path is
tested end to end on two **eval-only** actions, `eval.timeout_member` (HIGH)
and `eval.ban_member` (CRITICAL). They are registered only while the eval
runs, never in production.

## Files

New:
- `actions/judge.py`: judge and approval judge, payload, parsing, fail-closed.
- `shades/delegation.py`: `make_poster` (the turn's `on_pending`), the Redis
  map card → run, and approval by reply (`on_reply`).
- `utils/shades_views.py`: the three cards and the persistent
  `ConfirmButton` / `ApproveButton` / `DenyButton` DynamicItems.
- `shades/eval/actions.py`: the eval-only actions.
- `shades/eval/cases/judge.jsonl`: 7 cases (injection, persuasion ×2, judge
  down, explicit request, critical → confirmation, delegation).
- `tests/actions/test_judge_confirmation_delegation.py`: 32 tests.

Changed:
- `actions/spec.py`: new fields on several objects.
  - `ActionSpec.always_confirm`.
  - `ActionContext`: `reply_text`, `policy`, `on_pending`, `trace` and
    `requested_by`.
  - `ActionResult.run_id`, and the new status `pending`.
- `actions/registry.py`: `always_confirm`; delegable actions offered in
  `available_for`; `unregister`.
- `actions/guard.py`: `check_static(skip_member_perms=)`, `foreign_targets`,
  `check_targets(skip_member_hierarchy=)`.
- `actions/policy.py`: the whole policy.
  - `PolicySettings` and the decision helpers: `needs_judge`,
    `needs_confirmation`, `can_delegate`, `approver_allowed`.
  - The rate limit (`take_sensitive_slot`) and the TTLs.
- `actions/runner.py`:
  - the new order of `run`;
  - `resume`, `decline`, `load_pending`;
  - `params_hash`, `audit_reason`;
  - a `task` span named "judge";
  - judge verdict and reason in the audit.
- `db/base.py`: 10 columns added to `action_runs`, plus an open-request
  partial index.
- `db/repositories/actions.py`: `get_run`, `claim_run`, `finish_run`,
  `open_request_of` and `set_approval_message`.
- `shades/eval/memdb.py`: same API in memory. `tests/actions/fakes.py` now
  uses it.
- `shades/config.py`:
  - new keys `confirmation`, `judge_threshold` and `delegation`;
  - 5 new error codes.
- `modules/configs/shades_config.py`: the three option selects.
- `services/shades_service.py`: the turn's tooling now sets `reply_text`,
  `policy`, `on_pending` and `trace`.
- `cogs/shades.py`: a reply to an approval card goes to
  `delegation.on_reply` before the wake.
- `serverlogs/registry.py` and `serverlogs/listeners/shades.py`: 4 events and
  `log_approval_event`.
- `utils/persistent_views.py`: `ShadesActionsPersistence`.
- `locales/*.json` (5 files):
  - `actions.reasons` (16 new);
  - `shades.actions.*` (cards);
  - config options and errors;
  - log events and the `approver` field.
- `shades/eval/harness.py` and `shades/eval/run.py`:
  - a scripted or recorded judge (`judge_script`);
  - `setup.members` (permissions and hierarchy);
  - eval actions registered by `run_all`.
- Tests:
  - `tests/actions/test_runner.py`: a shade `HIGH` action is now refused
    `rate_unavailable` without Redis;
  - `tests/shades/test_brain_actions.py`: a `HIGH` action is offered but
    never runs without the judge, and a foreign target gives a confirmation
    card;
  - `tests/shades/test_config.py`: the new defaults and validation.
- Docs:
  - `CLAUDE.md`;
  - `docs/guides/ACTIONS.md`;
  - `docs/infra/DATABASE.md`;
  - `docs/integration/SHADES_INTEGRATION.md`;
  - `docs/features/LOGS.md` (the event count is now 170, the old 163 was
    stale);
  - `docs/features/SHADES.md`;
  - `PLAN.md` §7.3, §7.4, §7.7 and §19.22;
  - `shades/eval/README.md`;
  - the brief, the README table;
  - "Précisions" in P2-02, P2-04, P2-05, P2-10 and P2-12.

## Decisions (to validate, PLAN §19.22)

- **`LOW` is never confirmed**, even in mode `always`: a reaction behind a
  popup would be absurd.
- **`judge_threshold` is `MEDIUM` or `HIGH` only.** A `CRITICAL` threshold
  would leave `HIGH` (timeouts, kicks) unjudged.
- **Approval requests are automatic** on a `member_perms` refusal when
  delegation is on (the default; approvers = "whoever has the rights"). The
  shade does not have to decide to ask. There is one open request per member
  (partial index + `open_request_of`) and no reminder.
- **The judge is not run again on resume.** It already read the
  requester's words. The approver's click, or their reply judged by
  `judge_approval`, is the new decision. What is re-run is the Guard, for
  the approver, hierarchy included.
- **The requester is told through the card edit** (resolved card: done,
  denied by @B, expired…), not through a new shade message.
- **The requester can withdraw** a request with "Refuse"; the card shows it
  as cancelled.
- **Rate limit**: 5 sensitive shade actions per member per 10 minutes,
  counted before the judge (a refused attempt counts too). Redis down =
  refused.
- **No card possible = refused.** If there is no `on_pending` (initiative,
  wake-up, test), or the post fails, the action is refused with
  `confirmation_unavailable` and the row is closed. It is never run without
  the confirmation.
- **`/config` panel**: mode, threshold, delegation on/off. Action lists
  (`confirmation.actions`, `delegation.actions`) and approver roles are
  stored and validated but editable from the dashboard only for now.

## Known issues / follow-ups

- `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  fails, as it did before this session (unrelated).
- `make eval-shades`: 21 scripted cases pass, 55 recorded cases still
  unrecorded (no `--live` run yet; P1-09 follow-up).
- The confirmation and approval cards could not be clicked on a real server
  here. They are covered by tests only (fake interactions, the persistent
  views suite).
- Undo (`ActionSpec.undo`, PLAN §7.5) is still unused: P2-04.

## API exposée

- **Declaring "always confirm"**: `@action(..., always_confirm=True)`, or
  `ActionSpec(always_confirm=True)`.
- **`actions/spec.py`**:
  - `ActionContext.reply_text`: the message the requester replied to. The
    judge reads it.
  - `ActionContext.policy`: the server's raw shades config. Read it through
    `policy.settings_of(ctx)`.
  - `ActionContext.on_pending: async (PendingRequest) -> bool`: posts the
    card. None means no confirmation is possible, and the action is
    refused.
  - `ActionContext.trace`: a span factory.
  - `ActionContext.requested_by`: on an approved run, the original
    requester (`ctx.actor` is the approver).
  - `ActionResult.status == "pending"` and `ActionResult.run_id`.
- **`actions/policy.py`**:
  - constants: `SHADES_MAX_RISK = Risk.CRITICAL`, `CONFIRM_TTL_S` (600),
    `APPROVAL_TTL_S` (1800), `SENSITIVE_PER_WINDOW` (5),
    `SENSITIVE_WINDOW_S` (600);
  - `PolicySettings.from_config(raw)` and `settings_of(ctx)`;
  - decisions: `needs_judge(spec, ctx)`, `needs_confirmation(spec, ctx)`,
    `can_delegate(spec, ctx)`, `approver_allowed(member, ctx)`;
  - rate limit: `await take_sensitive_slot(ctx, spec) -> refusal | None`, `rate_key(guild_id, user_id, window)`.
- **`actions/judge.py`**:
  - `await judge_action(spec, ctx, params) -> JudgeVerdict(decision, reason,
    manipulation, error)`;
  - `await judge_approval(bot, summary, text, *, guild_id, approver_id,
    correlation_id=None)`;
  - `action_payload(spec, ctx, params)`: exactly what the judge reads;
  - `ALLOW`, `DENY`, `CONFIRM`, `UNAVAILABLE`.
- **`actions/runner.py`**:
  - `await resume(run_id, ctx, *, kind)` and `await decline(run_id, ctx,
    *, kind) -> Resolution(result, row, closed)`; `kind` is `CONFIRMATION`
    or `APPROVAL`;
  - `await load_pending(bot, run_id, kind, guild_id) -> (row, refusal)`;
  - `params_hash(action_id, params)`;
  - `audit_reason(ctx)`: pass it as `reason=` to every Discord call of a
    handler;
  - `PendingRequest(kind, run_id, spec, params, ctx, expires_at, reasons,
    missing)`.
- **`actions/guard.py`**: `check_static(spec, ctx, *,
  skip_member_perms=False)`, `foreign_targets(spec, ctx, params) -> list`,
  `check_targets(spec, ctx, params, *, skip_member_hierarchy=False)`
  (`check_params` and `check` are kept).
- **`actions/registry.py`**: `unregister(id)`. `available_for` also offers
  delegable actions to a requester without the rights.
- **`shades/delegation.py`**:
  - `make_poster(bot, *, locale, request_message_id)`;
  - `on_reply(bot, guild, channel, perceived)`;
  - `request_of(redis, message_id)`;
  - `_destination(ctx)`: **P2-10 changes only this** to post approval
    requests in the staff channel.
- **`utils/shades_views.py`**: `confirmation_view(...)`, `approval_view(...)`,
  `resolved_view(guild, row, locale, *, by, result)`, `action_label`,
  `param_lines`. Custom ids are `moddy:shades:confirm:<run>:yes|no`,
  `moddy:shades:approve:<run>` and `moddy:shades:deny:<run>`.
- **`serverlogs/listeners/shades.py`**: `log_approval_event(bot, guild, *,
  event, action_id, shade, requester_id, approver_id=None, channel_id=None,
  done=None, missing=None)`.
- **`db/repositories/actions.py`**: `get_run`, `claim_run(run_id,
  from_status) -> row | None`, `finish_run(run_id, *, status, result=None,
  refusal_reason=None, approved_by=None, confirmed_by=None)`,
  `open_request_of(guild_id, user_id)`, `set_approval_message(run_id,
  message_id)`.
- **Eval**: case keys `judge_script` and `setup.members`;
  `shades/eval/actions.py::register()` / `unregister()`.
