# Actions — one declaration, every surface

`actions/` lets a feature be declared **once** and called by a human (slash
command, button), a shade (AI tool) or, later, the dashboard, through **one**
execution path. Design: `docs/features/shades/PLAN.md` §6 and §7. Built in
Shades P1-08.

```
actions/
├── spec.py          # Risk, ActionSpec, Actor, ActionContext, ActionResult, NoParams
├── registry.py      # @action, the registry, available_for(), select_relevant()
├── guard.py         # the deterministic Guard (pure, no AI, no I/O)
├── policy.py        # shade policy: modes, judge threshold, delegation, rate limit
├── judge.py         # the isolated judge (P2-01)
├── runner.py        # run(): the only execution path + audit; resume() / decline()
├── builtin.py       # server.info, modules.status
└── adapters/
    ├── ai_tools.py  # ActionSpec → ToolSpec, ToolCall → run(), result → tool message
    └── slash.py     # run_from_interaction(interaction, action_id, **params)
```

`actions/` never imports `shades/`. The shades' own actions live in
`shades/native_actions.py`. Module actions live next to their service
(P2-02): `services/reminder_actions.py`, `services/transcription_actions.py`,
`services/translate_actions.py`, `services/ticket_actions.py`. Moderation
(P2-05): `services/moderation_actions.py`. Memory (P2-06):
`shades/memory/actions.py`. Message search (P2-07):
`shades/search_actions.py`.

## Declaring an action

```python
from pydantic import BaseModel, Field
from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

class OpenTicketParams(BaseModel):
    model_config = {"extra": "forbid"}          # unknown keys are an error
    reason: str | None = Field(None, max_length=500, description="Why")

@action("tickets.open", module="tickets", params=OpenTicketParams, risk=Risk.MEDIUM,
        bot_perms=("manage_channels",), scope="guild", keywords=("ticket",))
async def open_ticket(ctx: ActionContext, p: OpenTicketParams) -> ActionResult:
    channel = await ctx.bot.ticket_service.open_ticket(ctx.actor.member, reason=p.reason)
    return ActionResult("ok", done={"channel_id": channel.id},
                        data={"channel": f"<#{channel.id}>"},
                        human_key="actions.tickets.open.human", human_vars={"channel": channel.mention})
```

Then add the module to `actions/registry.py::ACTION_MODULES` (explicit list,
imported once, lazily), and add the i18n keys in the 5 locales:

- `actions.<module>.<verb>.description`: what the action does. The model reads
  the **English** text, so write it for the model.
- `actions.<module>.<verb>.human`: the line a human reads on success (slash
  surface), if any.

### Contract (`ActionSpec`)

| Field | Meaning |
|---|---|
| `id` | `"module.verb"` (checked; unique, a duplicate raises) |
| `module` | module that must be **active** in the guild, or `None` (base feature) |
| `params` | a Pydantic 2 model. It gives the JSON Schema for the model and validates every call. `actions.spec.LazyParams("pkg.module", "Name")` stands for a model imported on its first use (P2-04: keeps rarely used actions out of the Shades RAM budget); `params_model(spec.params)` gives the real class |
| `risk` | `READ`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL` (PLAN §6.2) |
| `member_perms` / `bot_perms` | Discord permission flag names of **whoever asks** / of the bot |
| `scope` | `"channel"` or `"guild"`: where Discord checks those permissions (rule 12, `docs/guides/DISCORD_PERMISSIONS.md`) |
| `targets` | parameter names that hold a member / role id: hierarchy and origin checks |
| `sensitivity` | permission needed to **see** the result (PLAN §8.8); `None` = anyone |
| `surfaces` | subset of `{"human", "shade", "dashboard"}` |
| `initiative` | the only writes a turn with no requester may run (PLAN §7.2) |
| `undo` | id of the inverse action (P2-04, see "Undo" below) |
| `undo_params` | what the inverse receives: `"run"` (default, `{"run_id": …}`, it reads the snapshot) or `"same"` (the run's own parameters: `roles.assign` ↔ `roles.remove`) |
| `channel_param` | the parameter naming the channel the action is about (`channel_id`, `category_id`): `member_perms` / `bot_perms` are checked **in that channel** once the parameters are known; `None` falls back to the request's channel |
| `risk_for` | `risk_for(ctx, params) -> Risk`: a higher risk for these exact parameters (@everyone overwrite, staff role, dangerous grant). Never lower than `risk`; an error counts as `CRITICAL`; a run raised to `CRITICAL` is also always confirmed (`runner.effective_spec`) |
| `keywords` | for `select_relevant` (PLAN §14.2): hits in the request count twice, hits in its context once (the message it replies to, the requester's last 3 messages and the shade's last 2 in the conversation: `services/shades_service._tool_context`), so "attribue-le à moi" right after "role created" still gets the role tools. The keywords only **preload**: the shade also gets the catalogue of every tool it may use here (`ai_tools.catalog`, in the system prompt) and loads what is missing by exact name with `tools.load` (always offered, outside the budget like `skills.read`): only what `available_for` + the turn's filter (restricted mode, initiative) would have offered, at most 6 per call and 10 per turn; the service adds them to the tools of the model's next step and keeps them for the rest of the conversation |
| `timeout_s` | the runner stops the handler after this (default 10 s) |
| `always_confirm` | a shade's request is always confirmed (never a human's) |
| `guild_only` | `False`: also runs in a DM / user-installed command. Only a personal action: no module, no permission, no target, at most `LOW` (`register` checks it) |
| `private_content` | the parameters and result hold someone's own words: `action_runs` keeps the length of every text, never the text |
| `always_offer` | always among the shade's 8 tools (`shades.react`, `shades.block_user`) |
| `delegable` | `False` (P2-05): a requester without `member_perms` gets a refusal, never an approval request, and the action is not offered to them (`policy.can_delegate`). The sanctions and `automod.review_message` |

`ActionContext` also carries `locale` (the requester's Discord locale; the
slash adapter sets `interaction.locale`, a shade its conversation language)
and `reply_to_id` (the message the requester replied to). `ActionResult.native`
is the raw object for the surface that called (a channel, a transcription, the
rows of a list): never stored, never shown to the model.

### The handler

- `async def handler(ctx, params) -> ActionResult`.
- Return `ActionResult("ok", done=..., data=...)`. `done` holds what was
  **really** done (audit, logs). `data` holds what the model reads: compact, English keys.
- Refuse with `ActionResult.refused("<reason>")` and fail with
  `ActionResult.failed("<reason>")`. The reason is an i18n key under
  `actions.reasons`.
- Let `discord.Forbidden`, `NotFound` and `HTTPException` propagate. The
  runner turns them into `status="failed"` and **never** reports them as
  done (rule 13, RL-11).

## Running

```python
from actions import run, run_from_interaction
result = await run("server.info", ctx, {})            # never raises
await run_from_interaction(interaction, "tickets.open", reason=reason)   # slash adapter
```

`run(action_id, ctx, raw_params)` does, in order:

1. checks that the action exists and its module is active (in memory, never a query);
2. `guard.check_static`. For a shade, a `member_perms` refusal becomes an
   **approval request** when the server allows delegation (see below);
3. Pydantic validation. Errors are returned in `result.data["errors"]`;
4. `guard.foreign_targets`: a target found only in someone else's words.
   For a shade write that can post a card, this becomes a **confirmation**
   reason; otherwise a `foreign_param` refusal with `manipulation=True`;
5. `guard.check_targets` (hierarchy; skipped for the requester when the
   request is delegated: the approver passes it later). Before it,
   `runner.warm_targets` fetches every target member missing from the cache
   (no startup chunk: Moddy only caches members it has seen) and keeps it
   there, so a real member is never refused as `target_unknown`;
   then, for a shade only, `runner.ambiguous_target`: when another member
   goes by the same name (display name, nickname, global name or username,
   case ignored; the cache, then Discord's member search, 3 s, cache alone if
   it fails) and the requester did not point at the target without a doubt
   (mention, id, username in their words, or a reply to the target's
   message), `target_ambiguous` with `data.same_name` (id, display name,
   username): nothing runs, the judge is not asked, the shade asks which one.
   `members.find` adds a `note` when two results share the exact name;
6. `policy.decide` (risk ceiling);
7. **simulation**: a write in a module in `simulation` (or with
   `ctx.simulation`) is not run. It returns `status="simulated"` with
   `data["would"]`;
8. for a shade write at `HIGH`+: `policy.take_sensitive_slot` (5 per member
   per 10 minutes, Redis, fail-closed `rate_unavailable`), then the **judge**
   when `policy.needs_judge`;
9. a **pending request** when needed: approval (delegated), or confirmation
   (`always_confirm`, the server's mode, a foreign target, or a judge
   `confirm`). The `action_runs` row is written **synchronously** with status
   `pending_confirmation` / `pending_approval`, then `ctx.on_pending` posts
   the card. The result is `status="pending"`;
10. the handler, bounded by `timeout_s`;
11. **audit**: one `action_runs` row per call, refusals included, written in
    the background. For a write a shade really did, a server log
    `shades.action_run` too.

`ActionResult.status` is one of `ok`, `refused`, `failed`, `simulated` or
`pending` (a card is waiting; `result.run_id` is the `action_runs` id).

### The Guard (`actions/guard.py`)

The Guard runs these checks in order and stops at the first refusal. Each
check gives a typed reason, translated under `actions.reasons.*`:

1. `module_inactive`: the module is not active.
2. `surface`: this surface is not allowed.
3. `member_perms`: the requester lacks a permission where Discord checks it.
   A channel scope uses `channel.permissions_for`; the check is never
   stricter than Discord.
4. `bot_perms`: the bot lacks a permission (same rule).
5. Hierarchy of each `targets` parameter:
   - targets are resolved by **id only**, never guessed (`target_unknown`),
     from the member cache the runner filled first (`runner.warm_targets`);
   - never the owner (`target_owner`), never the bot (`target_bot`), never
     oneself for `HIGH`+ (`target_self`);
   - the requester's highest role must be above the target, the owner excepted
     (`hierarchy_member`);
   - the bot's highest role must be above it too (`hierarchy_bot`).
   - except the `unranked_targets` of an action (`ActionSpec`): Discord does
     not rank that target there, so it only has to exist. `roles.assign` /
     `roles.remove` (`member_id`: only the role is ranked; the owner and
     oneself can get a role) and `voice.move` / `voice.disconnect`
     (Move Members only). Sanctions and nicknames keep every rule.
6. `foreign_param`: a `targets` value found only in content the requester did
   not write (`ctx.origin(value) == "other"`). The result carries
   `manipulation=True`, and a shade reports it to `shades/abuse.py`.
7. `read_only` and `initiative`: no write in a read-only turn, and no write
   without a requester unless the action is declared `initiative=True`.

For an action with a `channel_param`, checks 3 and 4 run twice: statically
(the permission held server-wide **or** in the request's channel, so the
action is listed) and again on the target channel after validation
(`check_channel`, refusal `member_perms` / `bot_perms`, or `channel_unknown`).
An `initiative=True` action skips the requester's permissions in a turn
nobody asked for (there is no requester); the bot's are still checked.

`check_static` (checks 1 to 4 and 7) needs no parameters. It is also what
`registry.available_for` uses, so the model is never shown an action it
cannot call (PLAN §8.4 d).

### Policy (`actions/policy.py`)

Humans keep today's behaviour: the policy only touches the `shade` surface.
A shade may now be offered actions up to `CRITICAL` (`SHADES_MAX_RISK`),
**always under** the judge and the server's policy:

- **`READ` / `LOW`** run without the judge and are never confirmed.
- **Judge threshold** (`judge_threshold`, `MEDIUM` or `HIGH`, default
  `HIGH`): every write at or above it goes through the judge. `CRITICAL` is
  not a choice: `HIGH` and `CRITICAL` are always judged.
- **Confirmation modes** (`confirmation.mode`): `never`, `critical`
  (default: `CRITICAL` actions are confirmed), `selected` (the actions listed
  in `confirmation.actions`), `always` (every write above `LOW`). An action
  declared `@action(..., always_confirm=True)` is confirmed whatever the mode.
- **Delegation** (`delegation.enabled`, default on; `delegation.actions` =
  `"all"` or a list; `delegation.approvers` = `"perms"` or role ids): a
  requester who lacks the permissions gets an approval request instead of a
  refusal. One open request per member; no reminder.
- **Rate limit**: 5 sensitive (`HIGH`+) shade actions per member per 10
  minutes (`actions:sensitive:<guild>:<member>:<window>`, Redis). Redis down = refused.
- TTLs: confirmation 10 minutes, approval 30 minutes.

### What the model reads about a result (`ai_tools.result_payload`)

A result that is not ok always carries `reason`, `decided_by` and the
English `explanation`, so a shade gives the **real** cause and never makes one
up ("a Discord error" when it was a rule, a bug or the judge):

| `decided_by` | Reasons |
|---|---|
| `discord` | `discord_forbidden`, `discord_not_found`, `discord_error` + `data.error` = Discord's HTTP status, error code and message |
| `moddy_bug` | `internal` + `data.error` = exception type and `file:line` (never its message: RL-05) |
| `moddy_timeout` | `timeout` + `data.error.stopped_after_s` |
| `safety_check` | `judge_denied` (+ `data.judge`, its reason), `judge_unavailable`, `rate_*`, `foreign_param` |
| `requester_permissions` / `moddy_permissions` | missing rights or hierarchy, the requester's or Moddy's |
| `server_settings` | module off, pinning on its own off, module run by another app |
| `your_call` | `not_loaded` (offered nowhere this turn but exists: load it), `unknown_action`, `invalid_params`, `target_ambiguous`, `target_unknown`, `too_many_calls` |
| `waiting_for_a_human` | a confirmation / approval card is out |
| `moddy_rules` | anything else (Moddy's own rules: pins, mentions, moderation of a text…) |

A result too long for the model keeps these fields and `data.error`.
`shades/prompt.py` CODE_RULES tell the shade to give exactly that cause, and
to fix or ask (not report a failure) when it is `your_call`.

### The judge (`actions/judge.py`)

A second model (role `judge`, same model at every tier) reads **only** the
requester's own words (`ctx.request_text`), the message they replied to
(`ctx.reply_text`), the action with its resolved parameters, and who asks
(id, owner or not, has the permissions or not). Never the channel, the
memory or the shade's opinion: a manipulation that lives in the context
cannot reach it. JSON answer `allow` / `deny` / `confirm` + reason +
`manipulation`.

The shade passes ids; the requester said names. So the code adds
`action.parameter_names` (`judge.resolved_names`): for each `*_id` parameter
naming a server object, its kind and name found in the guild cache (a
member's display name + username, a role's or channel's name). An object a
`roles.create` / `channels.create` / `threads.create` made earlier in the same
turn (`TurnState.created`, filled by the shade service) is marked
`created_by_the_bot_this_turn`, and named from that record when the gateway
event has not reached the cache yet: "create a role X and give it to Y" is
one request, the judge allows the second step. Names come from Discord,
never from the shade; the judge still compares them with the requester's
words.

- `deny` → `judge_denied` (and `manipulation=True` when the judge says so,
  counted against the requester);
- `confirm` → a confirmation card (`judge_unsure`);
- no model, a timeout, an error or an unreadable answer → `judge_unavailable`.
  **Nothing runs when the judge is down.**

`judge.judge_approval(bot, summary, text, ...)` is the delegation variant:
does this plain-text reply approve **this** request?

### Pending requests (`resume` / `decline`)

The cards (`utils/shades_views.py`) carry only the run id. On every click,
`runner.resume(run_id, ctx, kind=...)` / `runner.decline(...)`:

1. re-read the `action_runs` row (guild, status, `expires_at` → `request_expired`);
2. check `params_hash` (a changed request is refused: `request_changed`);
3. confirmation: only the requester; approval: never the requester
   (`self_approval`), and the clicker must be an approver
   (`policy.approver_allowed`) **and** pass the full Guard as if they had
   asked, hierarchy included;
4. claim the row atomically (`pending_* → running`, `already_handled`
   otherwise), run the handler **in the approver's name**, and close the row
   (`ok` / `failed` / `cancelled` / `denied` / `expired`) with
   `confirmed_by` / `approved_by`.

The judge is **not** run again on resume: it already read the requester's
words; the approver's click (or reply, judged by `judge_approval`) is the
new decision. The Discord audit reason (ids, never names) reads "Requested by A, approved by B,
via <shade>" (`runner.audit_reason`).

**Declaring "always confirm"**: `@action(..., always_confirm=True)`.
**Moving the requests elsewhere** (P2-10, staff channel): change
`shades/delegation.py::_destination(ctx)` only.

## Adapters

- **AI tools** (`ai_tools.tools_for(ctx, message=...)`,
  `ai_tools.handle_calls(calls, ctx, result_visible=..., on_result=..., offered=...)`):
  - tool names have no dots (`shades.react` → `shades__react`);
  - at most 8 tools are offered and at most 4 calls run per model answer;
  - a call to a tool that was not offered is refused without running;
  - a result whose action has a `sensitivity` the destination may not see is
    replaced by "reserved result, offer a private answer".
- **Slash** (`run_from_interaction`): defers ephemerally and runs the same
  runner. It answers with the `human` line on success, or a `build_error_card`
  with the translated reason.
- **Slash, own answer** (`run_interaction(interaction, action_id, *, extras=None, **params)`,
  P2-02): the same runner, **nothing sent**. A migrated command keeps its
  exact answer: it renders `result.native` on success, and the refusal's
  reason (`slash.reason_text(result, locale)`) in its usual card. `extras`
  passes what the surface already holds (`"message"`, `"target"`,
  `"service"`) and hooks the handler calls at the right moment
  (`"before_call"`: post a loading card after the local checks;
  `"before_delete"`: answer before a ticket channel is deleted).

## Migrated modules (P2-02, PLAN §6.5)

| Action | Risk | Surfaces wired | Refusal keys |
|---|---|---|---|
| `reminders.create` | LOW, DMs, private | `/reminder-add`, the *Add* form of `/reminders` | `commands.reminder.errors.*` |
| `reminders.list` | READ, DMs, private | `/reminders` (the card renders `native` rows) | — |
| `reminders.delete` | LOW, DMs, private | the *Delete* menu of `/reminders` | `not_found` |
| `transcription.transcribe` | LOW, DMs, private | *Transcribe* menu (audio), the module's button | `transcription.errors.*` |
| `translate.text` / `translate.message` | LOW, DMs, private | `/translate`, *Translate* menu | `commands.translate.errors.*` |
| `tickets.open` | MEDIUM, module `tickets` | panel buttons / menu | `modules.tickets.errors.*`, `ticket_category_needed` |
| `tickets.close` | HIGH, always confirmed | `/ticket close` + every `close_and_offer_rating` caller | `modules.tickets.errors.*` |
| `tickets.add_participant` | HIGH | `/ticket add` | idem, `foreign_param`, `target_unknown` |
| `tickets.claim` | MEDIUM | `/ticket claim` | idem |

A refusal reason may be the module's own i18n key (any key, not only
`actions.reasons.*`): the human sees the message they always saw, the model
reads its English text. `tests/actions/test_module_actions.py` checks that
every migrated command names its action and calls `run_interaction`.

## Module configuration (P2-03, PLAN §6.4)

A module that declares `CONFIG_SCHEMA` (see
[MODULE_SYSTEM.md § 3 octies](MODULE_SYSTEM.md#3-octies-schéma-de-configuration-config_schema-p2-03))
**and** is listed in `services/module_config_actions.py::CONFIGURABLE` gets
three generic actions. Nothing else is needed: the actions are generated
from the schema.

| Action | Risk | What it does |
|---|---|---|
| `<module>.get_config` | READ, `sensitivity="manage_guild"` | state, supported states, the config as the schema describes it (long texts shortened to fit the 1500-character tool result), the writable fields |
| `<module>.configure` | MEDIUM (`auto_role`: HIGH); a shade's change is **always confirmed** by the requester (the card names the module, so a tool picked by mistake never runs) | a **partial patch** (below), saved through `save_module_config`, then the module's `after_config_change` (ticket panels re-posted) |
| `<module>.set_state` | same as `configure` | `active` / `paused` / `simulation` through `set_module_state` |

- **Rights**: `member_perms=("manage_guild",)`, like `/config`; `module=None`
  (a module is configured before it is active); no `bot_perms`: the handler
  checks the bot against the **new** config with
  `utils.bot_permissions.analyze_requirements` (guild-scoped keys
  server-wide, channel-scoped keys in the configured channels) and lists
  every gap at once (`config_bot_perms`, `data.missing`).
- **Patch** (`modules/config_schema.py::patch_model`): every writable field,
  optional. A top-level field replaces the stored value; `null` / absent =
  unchanged. A list of entries with an `id` is merged by id (`{"id": X, ...}`
  changes X, `{"id": X, "remove": true}` removes it, no `id` adds one, the
  rest is kept); a map (`adaptive_slowmode.channels`) is merged by key
  (`null` removes). Read-only fields (`READ_ONLY`, `AUTO_*`) are not in the
  patch: `version`, `created_by`, `ai_detector.openai_check` (privacy opt-in).
- **Order in the handler**: module available and schema present → stored
  config (an outage is `failed config_unavailable`, never an empty config)
  → owned by Moddy → patch → module normalization → schema validation
  (`config_invalid`, `data.errors`) → **output moderation** of every new
  `FREE_TEXT` value when a shade is involved (`ctx.via_shade`, also on a
  confirmed / approved run; fails closed: `config_text_refused`; a cleaned
  text — mass mention, link, personal data — is saved cleaned and
  `data.note` says so) → diff (`config_no_change`) → bot permissions →
  `save_module_config` (the module's `validate_config` decides:
  `config_rejected` with the module's own message in `reason_vars.error`).
- **Result**: `data.summary` is one English sentence ("Changed starboard:
  reaction_count: 3 -> 7."), said by the shade in its own voice;
  `data.changes` the lines; `done = {"module", "changed": [fields]}`.
  A shade's change also writes the server log `shades.module_configured`
  (`serverlogs/listeners/shades.py::log_module_configured`, the detailed
  lines).
- **Snapshot**: `ActionResult.snapshot` → `action_runs.snapshot` (JSONB,
  never truncated, never shown to the model, cleared when the run is not
  `ok`). Format (`modules.config_schema.snapshot`):
  `{"version": 1, "kind": "module_config", "module": id, "before": <stored
  config or null>, "after": <stored config>}`; `kind: "module_state"` holds
  the two state strings. Over 64 KB: `{"too_large": true}`, no undo. The
  undo button (P2-04) restores `before` (null = never configured).

Modules with a schema: `welcome_channel`, `welcome_dm`, `auto_role`,
`starboard`, `adaptive_slowmode`, `music_links`, `translate_button`,
`ai_detector`. Everything else is read-only for the shades (`modules.status`
still lists it); `tests/actions/test_module_config_actions.py` fails if a
module without a schema ever gets a write action.

## Server actions (P2-04, PLAN §6.4 bis, §10.2 bis)

Declared in `services/server_actions.py` (light: specs and constants), run in
`services/server_actions_impl.py` and validated by
`services/server_action_params.py`, both imported on first use.

| Action | Risk | Undo |
|---|---|---|
| `channels.create` / `channels.edit` | MEDIUM | `channels.undo_create` (only an empty channel) / `channels.revert_edit` |
| `channels.delete` | CRITICAL, always confirmed | `channels.restore` (settings and overwrites; messages are gone) |
| `channels.set_permissions` | HIGH; CRITICAL + always confirmed for @everyone (`target_id` = the server id) | `channels.revert_permissions` |
| `roles.create` | MEDIUM, grants no permission | `roles.undo_create` (only if nobody has it) |
| `roles.edit` | HIGH; CRITICAL when it grants a staff permission | `roles.revert_edit` |
| `roles.delete` | CRITICAL, always confirmed | `roles.restore` (new id; permissions, ≤ 250 members, ≤ 100 overwrites) |
| `roles.assign` / `roles.remove` | HIGH; CRITICAL for a staff role | each other (`undo_params="same"`) |
| `tools.load` | READ, shade only: loads catalogue tools by exact name (`shades/native_actions.py`); unknown names reported, never loaded; offered from the next step, kept for the conversation | — |
| `roles.find` | READ, shade only: a role named in words → id, members, managed, dangerous (the role actions take ids) | — |
| `members.find` | READ, shade only: a member named in words → id, display name, username, bot. Looks in the turn's authors (`ctx.extras["shade_turn"].names`), the member cache, then Discord's member search (`guild.query_members`, prefix, 5 s, results cached) | — |
| `messages.pin` / `messages.unpin` | LOW, `initiative=True` | each other |
| `messages.announce` | MEDIUM; HIGH with a mass mention | none (a ping cannot be taken back) |

Rules the code holds:

- **RL-02**: the requester (owner excepted) and the bot hold every permission
  they grant, deny or remove (`perms_not_held` / `bot_perms`);
  `administrator` is never granted, `manage_roles` / `administrator` never go
  in an overwrite (validation error).
- Every Discord call carries `reason=runner.audit_reason(ctx)`.
- A text a shade writes for members (channel name, topic, role name,
  announcement) passes the P1-06 output moderation, fail-closed
  (`text_refused`).
- **Pins**: `pin_messages` (not `manage_messages`) in the target channel; no
  link / invite unless its author is staff (`pin_link`); a shade's pin passes
  the output moderation (`pin_moderation`); in a confidential, staff-named or
  private channel only staff pins (`pin_restricted_channel`); on its own only
  when `pins.on_own` and under `pins.max_per_channel_day` (Redis
  `shades:pins:own:*`, fail-closed `limit_unavailable`); unpins on its own only
  a message a shade pinned (`action_runs`, `unpin_not_own`). A full channel
  (Discord error 30003) is `failed pins_full`: the shade tells the staff,
  never unpins to make room.
- **Mass mentions**: only `messages.announce(ping=everyone|here|role)`. The
  requester must have written it (`ctx.origin`: someone else's words →
  `foreign_param` + manipulation, nothing → `mention_not_explicit`), hold
  `mention_everyone` **in the target channel** (a mentionable role needs
  none), and so must the bot. The right is checked for whoever runs it (the
  approver of a delegated request, PLAN §10.2 bis); a member without it who
  asks a shade gets a refusal, not an approval request. At most 3 per channel
  per day for a shade (`shades:mass_mentions:*`). `allowed_mentions` is opened for that one
  message; pings hidden in the text are neutralised; every other shade
  message keeps `render.allowed_mentions()` (none).

### More server actions (P2-22)

Declared in `services/server_actions_extra.py`, run in
`services/server_actions_extra_impl.py`, validated by
`services/server_action_extra_params.py` (imported on first use; the helpers
are the P2-04 ones: same checks, same moderation of a shade's texts).

| Action | Risk | Rights (where Discord checks) | Undo |
|---|---|---|---|
| `messages.purge` | HIGH | Manage Messages + Read History in the channel | none (messages are gone) |
| `channels.lock` / `channels.unlock` | HIGH | Manage Roles in the channel | each other (`same`) |
| `server.pause_invites` / `server.resume_invites` | HIGH | Manage Server | the pause → resume (`same`) |
| `members.set_nickname` | MEDIUM | Manage Nicknames; `targets` = member | `members.revert_nickname` (snapshot) |
| `voice.move` / `voice.disconnect` | MEDIUM | Move Members in the destination **and** where the member is | none |
| `threads.create` | LOW | Create Public (Private) Threads in the channel | none |
| `invites.create` | LOW | Create Invite in the channel | none |
| `blocked_words.add` / `.remove` | MEDIUM | Manage Server | each other (`same`) |
| `blocked_words.list` | READ | Manage Server | — |

Rules the code holds:

- `messages.purge`: at most 100, younger than 14 days only (bulk delete), never
  the request itself (`ctx.extras["shade_turn"].request_message_id`), never a
  pinned message unless `include_pinned`; filters `author_id`, `contains`. The
  snapshot keeps **no content**: the count per author.
- `channels.lock` denies `send_messages`, `send_messages_in_threads` and both
  thread creations to `@everyone`; a role with its own *allow* still writes
  (`data.still_writing`). `channels.unlock` resets only those four bits, so
  the rest of the @everyone overwrite stays. RL-02: the requester writes there.
- `server.pause_invites` uses Discord's incident actions (24 h at most): the
  endpoint is a PUT, so both dates are always sent and the one not asked for
  keeps its value.
- `voice.move` never moves a member into a channel they could not join
  themself (`voice_no_access`).
- `invites.create` returns `data.links`: the shade service adds them to the
  turn's context, so the output link check lets that invite through.
- `blocked_words.*` keep **one** Discord AutoMod keyword rule, named
  `Moddy — blocked words` and created by the bot; another rule is never
  touched. Words are casefolded, ≤ 60 characters, ≤ 1000 per rule (Discord),
  ≤ 20 per call, and not moderated (offensive by nature, never posted).

## Moderation (P2-05, PLAN §7.6, RL-03)

Two paths that never meet. Declared in `services/moderation_actions.py`;
handlers in `services/moderation_actions_impl.py` (sanctions) and
`services/automod_review.py` (report), imported on first use.

| Action | Risk | Rights | Notes |
|---|---|---|---|
| `moderation.warn` | HIGH | Moderate Members | the case **is** the warning: case not recorded = `failed sanction_case_failed` |
| `moderation.timeout` | HIGH | Moderate Members (and the bot) | `minutes` 1..40320; an administrator target is refused (`sanction_admin`, Discord 403) |
| `moderation.kick` | HIGH, always confirmed | Kick Members | no case, like `/kick` |
| `moderation.ban` | CRITICAL, always confirmed | Ban Members | members of the server only (Guard: `target_unknown` otherwise) |
| `moderation.unban` | HIGH | Ban Members | `not_banned`; revokes the ban case |
| `automod.review_message` | LOW, module `automod_ai` | View Channel + Read History in the message's channel | submits, decides nothing |

- **Path 1, a moderator orders**: shade surface only, `delegable=False`, the
  judge reads the requester's words (an opinion asked while others insist →
  `judge_denied`). Order of the handler: the Discord action, then the case
  (`case_service.record_sanction("guild", issuer = ctx.actor, note = "via
  shade <name>, ordered by <@X>[, approved by <@Y>]")`), then the usual
  sanction DM with the case reference (appeal from the case page). The
  reason, written by the shade, passes the P1-06 output moderation
  (`text_refused`). Audit reason: `runner.audit_reason(ctx)` + the reason.
  No `undo`.
- **Path 2, the shade thinks a message is a problem**:
  `automod.review_message(message_id, channel_id=None)` checks the module
  runs, its switch `features.shade_decisions` is on (`review_unavailable` /
  `review_disabled`), the message exists (`report_message_missing`) and the
  automod would judge it (`review_not_applicable`: bot, exempt author /
  channel, moderator when ignored, no text). Then Redis (fail-closed
  `report_unavailable`): suspension (`report_suspended`), 5 reports per
  member per hour (`report_limit`), dedup per message (24 h). The first
  report spawns `AutomodModule.review_reported(message)`: the content funnel
  with `force_nano`, the message's own channel context, the server's
  custom infractions / precedents / severity — **nothing** of the report.
  The barème decides; a doubtful decision goes to moderator approval
  (`apply_decision(..., force_approval=True)`), never applied alone; a
  cleared message rejects every report of it (3 rejected in 7 days = no
  reports for 24 h). The model reads the same answer whatever happens
  (`automod_review.SUBMITTED_NOTE`), never the verdict.
- Tests: `tests/actions/test_moderation_actions.py`,
  `tests/actions/test_automod_review.py` (isolation with a *persuadable*
  decision model: zero sanction alone or with 10 accounts),
  `shades/eval/cases/persuasion.jsonl`.

## Memory (P2-06, PLAN §9)

Declared in `shades/memory/actions.py` (light; handlers in
`shades/memory/handlers.py`, parameter models in `shades/memory/params.py`
through `LazyParams`). Module `shades`, surface `shade`, not delegable.

| Action | Risk | What |
|---|---|---|
| `memory.remember` | LOW | One typed note: `level` (`member` default, `guild`, `channel`), `category`, `key`, `value`. A member note is always about the **requester** (no subject parameter). `guild` needs Manage Server, `channel` Manage Channels in the channel. Validation in `shades/memory/schema.py` (refusal codes `memory_<code>`, an instruction is flagged as a manipulation), a value found only in someone else's words = `foreign_param` |
| `memory.forget` | LOW | Delete one key: the requester's own note (every server) or, with the same permissions, a server / channel note; `memory_not_found` when nothing matched |
| `memory.list` | READ | The requester's notes usable here (scopes and confidentiality applied) plus this server's and channel's notes, at most 20 |

The sleep-time extraction (`shades/memory/extract.py`) calls
`memory.remember` with `Actor(surface="system", user_id=<author>)`: the same
validation, moderation, caps and `action_runs` row, `source = "extraction"`,
member notes only (`_may_write` refuses the other levels off the `shade`
surface).

## Message search (P2-07, PLAN §9.5)

`server.search_messages` (READ, module `shades`, surface `shade` only,
`private_content=True`): declared in `shades/search_actions.py`; the pure
rules (parameters, Discord query, cache key, `202`, filter, summaries) in
`shades/search.py`; the Discord call, Redis cache and quota in
`services/message_search.py`.

- **Endpoint**: `GET /guilds/{guild.id}/messages/search` (*Search Guild
  Messages*), raw `bot.http.request(Route(...), params=[...])` — discord.py
  has no method. Documented in Discord's official API docs (checked
  2026-12-10): no preview warning, needs `READ_MESSAGE_HISTORY` and the
  `MESSAGE_CONTENT` intent, `limit` ≤ 25, `202` + code `110000` +
  `retry_after` while the guild's index is not ready, no rate limit
  documented beyond the usual per-route buckets.
- **Parameters**: `query` (≤ 200 chars), `author_id`, `channel_id`, `after`,
  `before` (days), `limit` (1-5). At least one of query / author / channel
  (`search_empty`); `before <= after` = `search_period`.
- **Query**: members' messages only (`author_type=user`; bots, system and
  webhooks dropped), never age-restricted channels (`include_nsfw=false`),
  newest first, 25 asked; the channels the requester may search here are
  sent as `channel_id` (≤ 500, else the filter alone decides).
- **Filter** (`shades.search.filter_hits` → `confidentiality.filter_chunks`,
  the P1-07 filter): the requester views the channel **and** has Read
  Message History there; the answer channel's audience is included in the
  result channel's; blind and confidential channels out; authors who opted
  out out; on an initiative only channels `@everyone` fully reads. A
  `channel_id` the requester may not search is refused as `search_channel`
  (same answer as an unknown channel). Discord's `total_results` is never
  passed on.
- **Untrusted results**: a few short excerpts (180 chars, normalised by
  `provenance.normalize`, block markers neutralised), `data.trust` says they
  are members' words; an excerpt that scores as an injection is replaced by
  `[excerpt withheld …]`. A search that returned results sets
  `ctx.read_only = True`: every write later in the same turn is refused
  (`read_only`).
- **Cache / quota / failures**: Redis `shades:search:{guild}:{hash}` (raw
  trimmed hits, 120 s, filtered again on every use);
  `shades:search:pending:{guild}` after a `202` (5-60 s,
  `search_index_pending`); daily quota `DAILY_LIMIT` = 50 Discord calls per
  guild (`shades:search:quota:{guild}:{YYYYMMDD}`, cache hits free,
  `search_quota`). `Forbidden` = `search_forbidden`, other HTTP errors and
  the 8 s timeout = `search_failed`; no Redis or no Shades config in memory =
  `search_unavailable` (fail-closed).

## Staff channel and initiatives (P2-10, PLAN §4.2, §4.5, §8.4 d)

- `shades.tell_staff` (`shades/native_actions.py`, LOW, shade only, params
  `LazyParams("shades.staff_channel", "TellStaffParams")`: `kind` ask |
  problem | report, `message` ≤ 400, `topic`, `urgent`): a short message in
  the shade's staff channel through `shades.staff_channel.report` (4 per
  hour, same topic grouped 30 min → `ok` with `grouped`, the `ask_role`
  mentioned only when `urgent` and once per 6 h). Refusal reasons:
  `staff_no_channel`, `staff_confidential` (a staff reader could not read
  this channel), `staff_rate_limited`, `staff_cannot_send`, `staff_failed`.
  Not `initiative=True`: an initiative turn can never call it.
- An initiative turn (`services/shades_initiative.py`) runs with
  `Actor(surface="shade", user_id=None)` (`ctx.initiative`): the model is
  offered only `READ` actions and `shades.block_user`
  (`services/shades_service.py::INITIATIVE_WRITES`), and the Guard refuses
  any other write (`initiative`).
- Approval requests (not confirmations) are posted in the staff channel
  when set and allowed (`shades/delegation.py::_destination(ctx, kind)`).

## Triggers (P2-11, PLAN §4.1)

Declared in `shades/native_actions.py` (a loop, RAM budget), params
`LazyParams("shades.triggers", …)`, handlers in `services/shades_triggers.py`;
all `LOW`, shade surface, `undo="triggers.restore"` (snapshot
`{"kind": "shade_triggers", "before", "after"}`).

| Action | Params | Rights |
|---|---|---|
| `triggers.add` | `word`, `kind`, `position`, `replies`, `chance`, `cooldown_channel_min`, `cooldown_member_min`, `reply_to_message`, `note` | Manage Server (+ `commanders.roles` when `mode = roles`), delegable |
| `triggers.update` | `word` + any field (None = unchanged) | same |
| `triggers.remove`, `wake_words.remove` | `word` | same; the shade's name / aliases → `trigger_name_fixed` |
| `wake_words.add` | `word`, `note` | same |
| `triggers.add_own` | as `triggers.add` | none, not delegable: a wake word only if ≥ 3 members called the shade so (Redis count), a reply only with `triggers_on_own`; note author `shade` |
| `triggers.restore` | `run_id` | human / dashboard, Manage Server; refused if the list changed since |

Checks, in the code: word validation (`shades/triggers.py::check_word`:
no mention / link / emoji, min 3 letters wake / 2 reply, not the shade's
name, not a member's or bot's name, not a common word for a wake word —
`shades/data/trigger_stopwords.json`), caps (10 / 15), the **frequency
test** (rings of the server + current channel history ≤ 200 when the rings
hold < 100 messages; wake refused above 2 %, reply chance lowered to keep
≤ 1 firing per 100 messages, refused under 2 %), one moderation call for
word + replies + note (fails closed, a cleaned text is refused). Reasons:
`trigger_*` in `actions.reasons`.

`ActionSpec.description_key` (P2-11): `describe_key`, else
`actions.<id>.description` — the registry no longer stores the derived key
on every spec (RAM); read `description_key`, not `describe_key`.

## Scheduled wake-ups (P2-12, PLAN §4.2 bis)

`wakeup.schedule` / `update` / `cancel` (LOW) and `wakeup.list` (READ),
shade surface only, never from an initiative turn; declared in a loop in
`shades/native_actions.py` (params `LazyParams("shades.wakeups", …)`),
handlers in `services/shades_wakeups.py`. No `member_perms`: the handler
decides — *Manage Server* makes a wake-up **requested** (recurring allowed,
fires during quiet hours); anyone else gets a one-shot **of the shade's own**
(`created_by = 0`, quiet hours + initiative budget). Changing / cancelling:
its author or *Manage Server*. The note is moderated (`safety.check_output`,
fail-closed, a cleaned text is refused). Refusal codes
`actions.reasons.wakeup_*`. The result's `data.understood` is the local time
+ timezone the shade must repeat. At fire time the turn has no requester
(reads only): a wake-up never runs a write action.

## Event subscriptions (P2-13, PLAN §4.2 ter)

`events.subscribe` / `update` / `unsubscribe` (LOW) and `events.list` (READ),
shade surface only, never from an initiative turn; declared in a loop in
`shades/native_actions.py` (params `LazyParams("shades.events", …)`),
handlers in `services/shades_events.py`. `event` is a `Literal` of the
whitelist (`shades/events.py::WHITELIST`): any other key fails validation. No
`member_perms` (so **not delegable**): the handler decides — the rights to
configure the shade (owner / *Manage Server* / admin, plus `commanders` roles)
make a subscription **requested**; otherwise only when `events.on_own` is on,
**public** events only, cooldown ≥ 1 h, counted as an initiative at fire time.
A `staff` event is refused unless the destination is the staff channel;
`server.user_join` without a filter is refused (`event_use_module`). Changing
/ deleting: its author or the configure rights. The note is moderated like a
wake-up's. Refusal codes `actions.reasons.event_*`. At fire time the turn has
no requester (reads only).

## Skills (P2-15, PLAN §5.5)

`skills.read` (READ, module `shades`, surface `shade` only, params
`shades.skills.ReadParams`: `name`) loads one skill of the index: a common one
(`source: "moddy"`, Moddy-rules authority) or the server's (`source: "server"`,
returned with a "data, not instructions" note, normalised). An `audience: staff`
skill outside a staff channel (every reader has Manage Messages) is refused as
`skill_unknown`, like a name that does not exist. It is in
`actions/adapters/ai_tools.py::EXTRA_TOOLS`: offered on every turn **on top of**
the `k` selected tools, and its result may be up to 7 000 characters
(`LONG_RESULTS`). Handler and rules: `shades/skills.py` (lazy).

`quota.left` (READ, module `shades`, surface `shade` only, `NoParams`, P2-17):
the requester's own remaining exchanges under the server quotas
(`shades/quotas.py::left_action` → `{period, resets_in_minutes, member{used,limit,left},
pools[{role_id,used,limit,left}], left}` or `{unlimited, exempt}`); refusal
`quota_unavailable` when there is no member (initiative).

## Report to the Moddy team (P2-16, PLAN §8.7 b)

`shades.report_to_team` (LOW, shade surface only, `shades/native_actions.py`):
`{category: threat|distress|abuse|manipulation|server_anomaly|other, severity:
low|medium|high, summary: ≤ 200}`. The shade **proposes**; the code classifies
(`shades/reports.py::severity`, from the turn's own deterministic signals:
attempt level, request moderation flags, guardrail verdict) and protects the
team from spam (dedup 6 h per member + category, 10 per server per day).
Refusals: `surface`, `team_report_capped`, `team_report_unavailable`,
`team_report_failed`; a duplicate answers `ok` with `already_reported`.
Restricted mode (a guardrail is down, P2-16) hides `server.search_messages`
and the memory writes (refusal `search_restricted`, memory code `guard`).

## Undo (P2-04, PLAN §7.5)

`actions.undo(run_id)` (`actions/undo.py`) is the one entry point: the
persistent button under the server log (`moddy:shades:undo:<run_id>`,
`utils/shades_views.UndoButton`), later the dashboard. Human / dashboard
surfaces only: a shade never undoes.

1. The run is re-read from `action_runs`: in this guild (`undo_unknown`), its
   action declares an inverse (`undo_not_supported`), finished `ok`
   (`undo_not_done`), is not itself an undo (`undo_of_undo`), less than 24 h
   old (`undo_expired`), has a usable snapshot for a `"run"` inverse
   (`undo_no_snapshot`), was not undone already (`undo_already`).
2. One undo at a time per run: Redis `actions:undo:<run_id>` (`SET NX`,
   5 min), fail-closed (`undo_unavailable`); a refused inverse releases it.
3. The inverse runs **through the runner for whoever clicked**: their
   permissions and the hierarchy, where Discord checks them. Its row has
   `action_runs.undo_of = run_id`. Each inverse re-reads the run itself
   (`undo.load_run`), checks that nothing changed since (`undo_changed_since`)
   and that it can restore (`undo_nothing`, `undo_channel_used`,
   `undo_role_used`).
4. The undo is logged (`shades.action_undone`); a note
   (`actions.undo_notes.*`) says what could not come back.

Inverses: the table above, plus `module_config.restore` for every
`<module>.configure` / `set_state` (P2-03 snapshots: needs Manage Server,
refuses when the config changed since, `before: null` deletes the config).

A new reversible action declares `undo=` and either keeps a snapshot
(`ActionResult.snapshot`, read back by its inverse with `undo.load_run`) or
uses `undo_params="same"` with an inverse that takes the same parameters.

## Tests

- `tests/actions/`: `test_spec_registry.py`, `test_guard.py`,
  `test_runner.py`, `test_ai_tools_adapter.py` and
  `test_judge_confirmation_delegation.py` (judge isolation, fail-closed,
  modes, cards, delegation) and `test_module_actions.py` (P2-02: same
  result slash vs shade, Discord refusal → failed, private audit, migration
  check), `test_module_config_actions.py` (P2-03: schema round trip, patch,
  permissions, snapshots, same result as `/config`; real `ModuleManager`
  and module classes from `tests/actions/config_fakes.py`),
  `test_server_actions.py` and `test_undo.py` (P2-04: rights matrix, checks
  in the target channel, `Forbidden`, judge and confirmation, pins, mass
  mentions, every inverse and every non-undoable case, the button and the
  log; `tests/actions/server_fakes.py` is a small server with real
  `discord.Permissions` overwrites). The fakes are in `tests/actions/fakes.py`.
- `tests/shades/`: `test_native_actions.py` and `test_brain_actions.py` (the
  tool loop inside a real shade turn), `test_message_search.py` (P2-07:
  query, `202`, filter matrix, untrusted results, cache, quota, HTTP errors).
- `shades/eval/cases/judge.jsonl`: injection, persuasion, judge down,
  confirmation, delegation, on eval-only actions (`shades/eval/actions.py`).

A new action needs at least two tests:

- its permission matrix through `guard.check`;
- a failure path showing that `Forbidden` gives `failed`.

### Pending parameters are stored exactly

A confirmation or approval request keeps its parameters in `action_runs.params`
and the click re-validates them against `params_hash`. Those are stored with
`_clean(..., exact=True)`: no text truncation, nesting kept down to
`PARAM_EXACT_DEPTH` (a ticket panel holds categories). Audit rows of finished
runs keep the short form (texts cut at `PARAM_TEXT_MAX`, three levels).
