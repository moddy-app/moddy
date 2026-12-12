# 2026-12-11 — Shades: temporary team Debug button

## What was done
- **Debug button under every shade message** (temporary). The turn's trace id
  is bound in a `ContextVar` (`shades/debug_button.py`); `shades/render.py`
  hangs a `DebugButton` (plain `ui.View` carrier, the message is plain text)
  on the last message the turn sends — answers, notices, refusals, error
  phrases, initiatives, wake-ups, event turns.
- **"Did not answer" card**: a call (wake, or `addressed == "yes"`) that ends
  with nothing sent gets a small Components V2 reply card with the outcome and
  the button (`run_turn` → `_debug_finish`). Also for calls stopped by the
  listener filters before any turn (`cogs/shades.py`: ignored channel,
  channel type, opted out, blocked / suspended, unknown custom shade,
  Brocoli channel), at most one per channel every 20 s, no excerpt stored.
  Never for observation mode or a name in passing the gate judged not for the
  shade (`gate_not_addressed`, `gate_not_called`).
- **Click** (`utils/shades_debug_views.py`): team only (any staff role,
  developer, super-admin; fail closed), answers ephemeral with `.md` + `.json`
  built by `services/shades_debug.collect_turn` + `shades/debug_export.build_single`:
  outcome explained, decision as the turn ended (+ duration, sent ids,
  excerpt), live switches at the click (breaker, channel pause, guard pause,
  block, opt-out, AI suspension, bot permissions in the channel, tier, own
  key), the `shade_turns` row (linked via `shades:debug:<id>:turn` written by
  `_record_turn`), channel ring and live conversations.
- `/dev shades export` now uses the same gathering code (`services/shades_debug.py`).
- Switch: `SHADES_DEBUG_BUTTON=0` (default on). Off in the Shades tests
  (conftest autouse) and in the eval harness.

## Files
New: `shades/debug_button.py`, `services/shades_debug.py`,
`utils/shades_debug_views.py`, `tests/shades/test_debug_button.py`.
Changed: `shades/render.py`, `services/shades_service.py`, `cogs/shades.py`,
`shades/debug_export.py`, `staff/commands/dev/shades/export.py`,
`utils/persistent_views.py`, `shades/eval/harness.py`,
`tests/shades/conftest.py`, 5 locales (`shades.debug.*`), docs
(CLAUDE.md, SHADES.md, TEST_REQUESTS.md, PERSISTENT_VIEWS.md).

## Known issues / follow-ups
- Remove the feature (or set `SHADES_DEBUG_BUTTON=0`) before Shades opens to
  real communities: the button and the card are visible to every member.
- Pre-existing: outcomes `guard_stopped` / `guard_blocked` are not in
  `TURN_OUTCOMES`, so those turns are never stored in `shade_turns` (insert
  refused, logged). The Debug file still has the decision for them.
- No card when Redis is down (`no_redis`): nothing can be stored.

## Follow-up (2026-12-12): "attribue-le à moi" answered "I cannot"
Found with the Debug button (turn 68): the tools were chosen from the current
message only ("attribue le à moi" has no "rôle"), so `roles.assign` was not
offered and the slots were filled with adaptive_slowmode / ai_detector; and
even offered, the model had no way to get the role's id.
- `select_relevant(..., context=)`: request hits ×2, context hits ×1; the
  context is the replied message + the requester's last 3 + the shade's last 2
  conversation messages (`_tool_context`; other members' words never count).
- Verbs for `roles.assign` (attribu, assign, asigna, atribu, zuweis, vergib)
  and `roles.remove` (retire, unassign, quita, entzieh).
- New READ action `roles.find` (shade only): role name → id, members,
  managed, dangerous. `roles.assign` description points to it.
- Tests: `tests/shades/test_tool_selection_context.py`.
- Debug card under a filtered call: the bot's nickname here (`guild.me.display_name`,
  "Noddy") instead of the shade's name, the conversation's language (not read for an
  ignored channel / opted-out member), and for a blocked member "Blocked until <t:…>"
  (`services/shades_debug.block_expiry`). The debug file's live state lists the
  member's blocks in force (source, level, reason, until).

## Follow-up (2026-12-12): tools.search

Jules asked for a tool that searches the other tools, and for the prompt to
say that a tool not offered can be reached another way.

- `tools.search` (READ, shade only, `shades/native_actions.py`): always offered
  outside the 8-tool budget (`ai_tools.EXTRA_TOOLS`). It lists the actions
  `registry.available_for` allows this requester here (risk ceiling, Guard:
  rights, read-only, initiative) minus the ones already offered, filtered by
  the turn's own filter (`TurnState.tool_filter`: restricted mode, initiative),
  scored by `ai_tools.search` (keywords ×3, words of the English description /
  id ×1, five-letter prefix). At most 4 per search, 8 per turn.
- `services/shades_service._Tooling._on_result` appends what was found to the
  very list the brain reads (`TurnInput.tools`), so the next model step gets
  them; the handler's `offered` list is re-read at each step. The DM (private)
  turn never gains a write. The debug file lists them (`decision.tools_found`).
- Prompt (CODE_RULES): search before saying you cannot; one request may need
  several tools; another tool only when it does exactly what was asked (the
  slowmode through the channel's settings), never another module's feature.
  The rights line counts the tools the search finds.
- Security unchanged: the search finds nothing the turn could not already have
  offered, and every call still goes through the runner (Guard, policy, judge).
- Cost: a turn with a search makes one more model call, and the changed tool
  list misses the prompt cache for the next step.
- Tests: `tests/shades/test_tool_search.py` (15).
