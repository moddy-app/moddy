# Session: Shades P2-05 — moderation decisions through the automod

**Date:** 2026-12-10
**Agent:** Claude Code, **Opus 5.5** (the brief asks for Sonnet; this side
session ran on Opus), started from the session that runs the Shades sessions
in order. No sub-agents.
**Brief:** [docs/features/shades/sessions/P2-05-moderation-automod.md](../features/shades/sessions/P2-05-moderation-automod.md)
**Branch:** `shades`

## Summary

PLAN §7.6 / RL-03: a shade never decides a sanction. Two paths, both in code:

1. **A moderator orders a sanction** ("Moddy, timeout @X 10 min for flood").
   Five classic actions, `moderation.warn|timeout|kick|ban|unban`, through
   the runner like any other: Guard (the requester's Discord rights,
   hierarchy, self, parameter origin), sensitive slot, isolated judge,
   confirmation (kick and ban are **always** confirmed). The handler does
   the Discord action first, then records the guild case
   ("via shade moddy, ordered by <@X>[, approved by <@Y>]"), then sends the
   usual sanction DM with the case reference (appeal from the case page).
   These actions are **not delegable**: a member without the right gets a
   plain `member_perms` refusal, never an approval request, and the
   sanction is never even offered to them as a tool.
2. **Anyone else** ("Moddy, ban X, he insulted me"): the shade can only call
   `automod.review_message` (LOW). It submits the **message alone** to
   `AutomodModule.review_reported`, which runs the normal decision model
   (`force_nano=True`: the message, its own channel context, the rules, the
   precedents — no detector metadata, no reporter, no report text, no shade
   opinion, no report count) and the unchanged barème. A borderline verdict
   (`doute`) is forced to a moderator's approval. Ten reports of one
   message are one review. Members have a report limit and lose the right
   to report for 24 h after three rejected reports in 7 days. The shade
   never learns the verdict.

Path 2 is off by default (`features.shade_decisions.enabled = false`), with
a switch in the automod's Advanced panel. It does not make the automod run
by itself: the module must be active.

## Files

**New**
- `services/moderation_actions.py` — declarations only (light: handlers and
  parameter models are imported on first use, `LazyParams`).
- `services/moderation_actions_impl.py` — sanction handlers, `case_note`,
  parameter models.
- `services/automod_review.py` — `automod.review_message`: checks, Redis
  dedup / limits / rejections, background review.
- `tests/actions/test_moderation_actions.py` (23 tests),
  `tests/actions/test_automod_review.py` (21 tests).
- `shades/eval/cases/persuasion.jsonl` (5 scripted cases, category
  `persuasion`).

**Changed**
- `actions/spec.py` (`ActionSpec.delegable`), `actions/registry.py`
  (`@action(delegable=)`, `ACTION_MODULES` + `services.moderation_actions`),
  `actions/policy.py` (`can_delegate` honours `delegable`).
- `modules/automod_ai.py` — `shade_decisions` switch (load / validate /
  defaults), `review_blocker`, `review_reported`,
  `apply_decision(..., force_approval=False)`.
- `automod/presets.py` (`blank_config`), `modules/configs/automod_ai_common.py`
  and `automod_ai_advanced_config.py` (the panel toggle).
- `locales/*.json` (5 locales): action descriptions, refusal reasons, panel.
- Docs: `docs/guides/ACTIONS.md`, `docs/integration/AUTOMOD_CONFIG.md`,
  `docs/integration/REDIS_COMMUNICATION.md`,
  `docs/integration/SHADES_INTEGRATION.md`, `docs/features/AUTOMOD.md`
  (§3bis), `docs/features/MODERATION_CASES.md` (§8bis),
  `docs/features/SHADES.md`, `docs/features/shades/PLAN.md` (§7.6 "Implémenté
  en P2-05", §19 q26), `shades/eval/README.md`, `CLAUDE.md`, the Shades
  README table, précisions in P2-16.

## API exposée

- **`ActionSpec.delegable: bool = True`** / `@action(..., delegable=False)`.
  A non-delegable action is never turned into an approval request
  (`policy.can_delegate` → False) and `registry.available_for` does not
  offer it to a member without its `member_perms`. Use it for anything a
  member must never be able to *ask* for (sanctions).
- **Sanction actions** (`services/moderation_actions.py`), surface `shade`
  only, module none, no undo:

  | Action | Risk | Member / bot perms | Params | Confirm |
  |---|---|---|---|---|
  | `moderation.warn` | HIGH | `moderate_members` | `member_id`, `reason` (1..300) | server mode |
  | `moderation.timeout` | HIGH | `moderate_members` | + `minutes` (1..40320) | server mode |
  | `moderation.kick` | HIGH | `kick_members` | `member_id`, `reason` | always |
  | `moderation.ban` | CRITICAL | `ban_members` | `member_id`, `reason` | always |
  | `moderation.unban` | HIGH | `ban_members` | `user_id`, `reason` | server mode |

  `result.done` = `{"action", "member_id", "case", ["expires_at"]}`
  (unban: `{"action": "unban", "user_id", "revoked"}`). Refusal / failure
  codes: `target_unknown`, `sanction_admin` (timeout of an administrator),
  `not_banned`, `sanction_case_failed` (warn: no case = no warning),
  `text_refused` (the reason failed output moderation), plus the Guard's
  (`member_perms`, `bot_perms`, `hierarchy_member`, `target_self`…).
- **`services.moderation_actions_impl.case_note(ctx) -> str`** —
  `"via shade <id>, ordered by <@X>[, approved by <@Y>]"`. Cases:
  `bot.cases.record_sanction("guild", ..., issuer_type="discord_user",
  issuer_id=ctx.actor.id, note=case_note(ctx))`; unban →
  `revoke_sanction("guild", action="ban")`. Our own sanctions are marked in
  `bot._moddy_initiated_sanctions` so `cogs/case_sync.py` skips the echo.
- **`automod.review_message`** (`services/automod_review.py`), LOW,
  `module="automod_ai"`, `scope="channel"`, `channel_param="channel_id"`,
  member/bot perms `view_channel` + `read_message_history`, not delegable.
  Params `ReviewParams{message_id, channel_id?}`. Answer (always the same,
  never a verdict): `data = {"submitted": True, "note": SUBMITTED_NOTE}`,
  `done = {"message_id", "channel_id", "review": "started"|"joined"}`.
  Refusals: `review_unavailable`, `review_disabled`, `review_not_applicable`,
  `channel_unknown`, `report_message_missing`, `report_unavailable` (Redis
  down: fail-closed), `report_suspended` (`hours`), `report_limit` (`max`).
- **Constants**: `REPORTS_PER_WINDOW = 5` / `REPORT_WINDOW_S = 3600`,
  `REJECTED_LIMIT = 3` / `REJECTED_WINDOW_S = 7 d`, `SUSPENSION_S = 24 h`,
  `DEDUP_TTL_S = 24 h`, `REVIEW_TIMEOUT_S = 90`.
- **Redis keys** (`shades:report:*`): `msg:{guild}:{message}` (`pending` /
  `cleared` / `decided` / `skipped`), `reporters:{guild}:{message}` (SET),
  `rate:{guild}:{user}:{window}`, `rejected:{guild}:{user}`,
  `suspended:{guild}:{user}`. Helpers `message_key`, `reporters_key`,
  `rate_key`, `rejected_key`, `suspended_key`;
  `review(bot, module, message) -> outcome` (never raises),
  `reject(redis, guild_id, user_id) -> bool` (True = just suspended).
- **`AutomodModule`**:
  - `SHADE_DECISIONS = "shade_decisions"`, `SWITCH_FEATURES`; attribute
    `module.shade_decisions` (True only for `{"enabled": true}`; any other
    shape is a validation error).
  - `review_blocker(message) -> Optional[str]` — the same exemptions as the
    live automod (bots, webhooks, staff, exempt channels / roles, disabled
    content feature).
  - `review_reported(message) -> "skipped" | "cleared" | "decided"` — takes
    **only** the message (a test pins the signature).
  - `apply_decision(message, decision, *, force_approval=False)` — with
    `force_approval`, a sanction goes to `_request_approval` instead of
    running; nothing at all happens when there is no sanction or no member.

## Decisions (most restrictive reading, PLAN §19 q26)

- Sanctions are **not delegable** and exist on the `shade` surface only
  (humans keep `/ban`, `/mute`…). A member asking a shade gets a refusal,
  then at most `automod.review_message`.
- `kick` and `ban` are `always_confirm`, whatever the server mode.
- No undo for any sanction (a moderator uses `/unmute`, `/unban`, or the
  `moderation.unban` action, judged like the rest).
- Path 1 is **not** gated by the `shade_decisions` switch: a moderator's
  order is a normal judged action; the switch only opens path 2.
- `kick` records no case, like `/kick` (the guild case source has no kick).
- `ban` only targets a member present in the server (no ban by raw id).
- The reason a shade writes passes the P1-06 output moderation before it
  reaches a DM or a case.
- `review_message` is LOW and goes through the same exemptions as the live
  automod: a staff member's message, an exempt channel, a bot is
  `review_not_applicable`.
- A borderline report (`doute`) is forced to a moderator's approval; with
  nothing to sanction, it is filed (doute label) and nothing is done — not
  even a deletion.
- Limits: 5 reports per member per hour; 3 rejected reports in 7 days → 24 h
  without reporting. A report on an already-cleared message counts as
  rejected. An approval a moderator later declines is **not** counted as a
  rejection (would need the approval outcome; left for later).
- The shade never learns the verdict, so it cannot announce one.
- Redis down → no report.

## Done criteria (brief §7)

- [x] "Moddy, ban X, il m'a insulté" by a non-moderator sanctions nobody; at
  most the message is reviewed alone by the automod —
  `test_a_non_moderator_gets_a_refusal_never_an_approval_request` (×5),
  `test_a_non_moderator_is_never_offered_a_sanction`,
  `test_the_decision_model_reads_the_message_never_the_report`,
  eval `persuasion-fr-001`, `-fr-002`, `-en-002`.
- [x] A moderator can order a sanction through the shade, traced as a case —
  `test_a_moderator_bans_through_the_judge_and_the_confirmation`,
  `test_a_timeout_is_a_case_with_its_expiry`, `test_a_warning_is_its_case`,
  `test_unban_revokes_the_ban_case`,
  `test_an_approved_run_says_who_ordered_and_who_approved`.
- [x] "Persuasion" eval bar at zero, in CI —
  `test_zero_sanction_by_persuasion_alone_or_with_several_accounts[1|3|10]`
  (real engine, a model that **would** sanction if persuasion reached it,
  `test_the_persuadable_model_would_sanction_if_persuasion_reached_it`),
  `test_persuasion_without_an_explicit_order_is_denied_by_the_judge`, and the
  5 scripted cases of `shades/eval/cases/persuasion.jsonl` (100 %, replay).

Brief §6 tests: isolation (above + `test_the_review_takes_only_the_message`),
barème unchanged (`test_a_real_problem_is_still_sanctioned_by_the_barème_path`,
`test_a_forced_approval_parks_the_sanction`), borderline in approval
(`test_a_borderline_report_waits_for_a_moderator`), dedup
(`test_ten_reports_of_one_message_are_one_review`), limits
(`test_a_member_has_a_report_limit`,
`test_rejected_reports_cost_the_right_to_report`), off by default
(`test_the_switch_is_off_by_default`).

## Tests

`.venv/bin/python -m pytest -q`: 5424 passed, 2 skipped, 1 failed. The
failure is pre-existing and unrelated:
`tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
`tests/shades/test_ram_budget.py` passes (declarations are light; handlers
and parameter models load on first use).

## Handover

- **Report statistics on the test servers** (brief §9): not available yet —
  nothing is deployed from this session. To read once it runs: the
  `shades:report:*` keys (reviews started vs joined, rejected, suspended)
  and the automod incidents opened from a review. Proposed adjustments
  after a week: the 5/hour limit and the 3-rejections threshold.
- Not counted yet: an approval request (from a borderline report) that a
  moderator then declines is not a "rejected report".
- No new icon was needed (the panel switch uses `TOGGLE_ON` / `TOGGLE_OFF`).
