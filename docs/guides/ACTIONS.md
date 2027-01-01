# Actions — one declaration, every surface

`actions/` lets a feature be declared **once** and called by a human (slash
command, button), later the dashboard and the shades (AI tools), through
**one** execution path: Guard, policy, simulation, handler, audit. Design:
`docs/features/shades/PLAN.md` §6 and §7.

**Rule for every module feature** (CLAUDE.md, rule 14): what a member can *do*
with a module is an action in `services/<module>_actions.py`, and its slash
command / button calls it through the adapter. A module's configuration is
described by a `CONFIG_SCHEMA` (see "Module configuration" below and
[MODULE_SYSTEM.md § 3 octies](MODULE_SYSTEM.md)).

```
actions/
├── spec.py          # Risk, ActionSpec, Actor, ActionContext, ActionResult, NoParams, LazyParams
├── registry.py      # @action, the registry (ACTION_MODULES), available_for(), select_relevant()
├── guard.py         # the deterministic Guard (pure, no AI, no I/O)
├── policy.py        # shade policy: modes, judge threshold, delegation, rate limit
├── runner.py        # run(): the only execution path + audit; resume() / decline()
├── undo.py          # actions.undo(run_id): the generic undo
├── builtin.py       # server.info, modules.status
└── adapters/
    └── slash.py     # run_from_interaction / run_interaction (slash command, button)
```

`actions/` never imports `shades/`. Module actions live next to their
service: `services/reminder_actions.py`, `services/transcription_actions.py`,
`services/translate_actions.py`, `services/ticket_actions.py`,
`services/privacy_actions.py`,
`services/module_config_actions.py`. The audit table is `action_runs`
(`bot.db.actions`, `db/repositories/actions.py`, docs/infra/DATABASE.md).

### What is not here yet (Shades)

The shade surface exists in the contract (`Actor(surface="shade")`,
`ActionContext.via_shade`, the policy) but no consumer uses it in this
codebase yet. Three pieces ship with Shades and are **absent**, so their paths
fail closed:

| Piece (Shades) | Without it |
|---|---|
| The isolated judge (`actions/judge.py`, a second model) | a shade write at or above the judge threshold is refused `judge_unavailable` |
| The output moderation of a shade's text (`shades.safety`) | a `FREE_TEXT` field written by a shade is refused `config_text_refused`; a shade's transcription is refused |
| The AI tools adapter (`actions/adapters/ai_tools.py`), the shade server logs and the undo button | nothing offers actions to a model; no `shades.*` log is written |

Server actions (channels, roles, pins…) and `automod.review_message` are not
here: they stay with Shades. The `moderation.*` actions exist for **people
only** (`surfaces=("human",)`, see *Migrated modules*); Shades adds its surface
when it lands.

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
| `params` | a Pydantic 2 model. It gives the JSON Schema for the model and validates every call. `actions.spec.LazyParams("pkg.module", "Name")` stands for a model imported on its first use (keeps rarely used actions out of the RAM budget); `params_model(spec.params)` gives the real class |
| `risk` | `READ`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL` (PLAN §6.2) |
| `member_perms` / `bot_perms` | Discord permission flag names of **whoever asks** / of the bot |
| `scope` | `"channel"` or `"guild"`: where Discord checks those permissions (rule 12, `docs/guides/DISCORD_PERMISSIONS.md`) |
| `targets` | parameter names that hold a member / role id: hierarchy and origin checks |
| `sensitivity` | permission needed to **see** the result (PLAN §8.8); `None` = anyone |
| `surfaces` | subset of `{"human", "shade", "dashboard"}` |
| `initiative` | the only writes a turn with no requester may run (PLAN §7.2) |
| `undo` | id of the inverse action (see "Undo" below) |
| `undo_params` | what the inverse receives: `"run"` (default, `{"run_id": …}`, it reads the snapshot) or `"same"` (the run's own parameters: `roles.assign` ↔ `roles.remove`) |
| `channel_param` | the parameter naming the channel the action is about (`channel_id`, `category_id`): `member_perms` / `bot_perms` are checked **in that channel** once the parameters are known; `None` falls back to the request's channel |
| `risk_for` | `risk_for(ctx, params) -> Risk`: a higher risk for these exact parameters (@everyone overwrite, staff role, dangerous grant). Never lower than `risk`; an error counts as `CRITICAL`; a run raised to `CRITICAL` is also always confirmed (`runner.effective_spec`) |
| `keywords` | for `select_relevant` (PLAN §14.2): words of a request that make the action relevant (a shade preloads the matching tools) |
| `timeout_s` | the runner stops the handler after this (default 10 s) |
| `always_confirm` | a shade's request is always confirmed (never a human's) |
| `guild_only` | `False`: also runs in a DM / user-installed command. Only a personal action: no module, no permission, no target, at most `LOW` (`register` checks it) |
| `private_content` | the parameters and result hold someone's own words: `action_runs` keeps the length of every text, never the text |
| `always_offer` | always among the tools offered to a shade |
| `delegable` | `False`: a requester without `member_perms` gets a refusal, never an approval request, and the action is not offered to them (`policy.can_delegate`) |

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
   goes by the same name and the requester did not point at the target
   without a doubt (mention, id, username, or a reply to their message),
   `target_ambiguous` with `data.same_name`: nothing runs;
6. `policy.decide` (risk ceiling);
7. **simulation**: a write in a module in `simulation` (or with
   `ctx.simulation`) is not run. It returns `status="simulated"` with
   `data["would"]`;
8. for a shade write at `HIGH`+: `policy.take_sensitive_slot` (5 per member
   per 10 minutes, Redis, fail-closed `rate_unavailable`), then the **judge**
   when `policy.needs_judge` — absent here, so `judge_unavailable`;
9. a **pending request** when needed: approval (delegated), or confirmation
   (`always_confirm`, the server's mode, a foreign target, or a judge
   `confirm`). The `action_runs` row is written **synchronously** with status
   `pending_confirmation` / `pending_approval`, then `ctx.on_pending` posts
   the card. The result is `status="pending"`;
10. the handler, bounded by `timeout_s`;
11. **audit**: one `action_runs` row per call, refusals included, written in
    the background (`private_content`: the length of every text, never the
    text).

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
     not rank that target there, so it only has to exist (giving a role:
     only the role is ranked; moving someone in voice: Move Members only).
     Sanctions and nicknames keep every rule.
6. `foreign_param`: a `targets` value found only in content the requester did
   not write (`ctx.origin(value) == "other"`). The result carries
   `manipulation=True` (a shade reports it).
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

### Pending requests (`resume` / `decline`)

The cards (posted by the consumer through `ctx.on_pending`; Shades has
them) carry only the run id. On every click,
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
words; the approver's click is the new decision. The Discord audit reason (ids, never names) reads "Requested by A, approved by B,
via <shade>" (`runner.audit_reason`).

**Declaring "always confirm"**: `@action(..., always_confirm=True)`. A
human who asked for it themselves is never asked to confirm.

## Adapters

- **Slash** (`run_from_interaction`): defers ephemerally and runs the same
  runner. It answers with the `human` line on success, or a `build_error_card`
  with the translated reason.
- **Slash, own answer** (`run_interaction(interaction, action_id, *, extras=None, **params)`):
  the same runner, **nothing sent**. A migrated command keeps its exact
  answer: it renders `result.native` on success, and the refusal's reason
  (`slash.reason_text(result, locale)`) in its usual card. `extras` passes
  what the surface already holds (`"message"`, `"target"`, `"service"`) and
  hooks the handler calls at the right moment (`"before_call"`: post a
  loading card after the local checks; `"before_delete"`: answer before a
  ticket channel is deleted).
- **Text** (`adapters/text/`): runs the callback of the slash command for a typed
  line (`!ban`), so it reaches the runner through the two functions above, with
  the surface `text`. See [TEXT_COMMANDS.md](TEXT_COMMANDS.md).

## Migrated modules

| Action | Risk | Surfaces wired | Refusal keys |
|---|---|---|---|
| `reminders.create` | LOW, DMs, private | `/reminder-add`, the *Add* form of `/reminders` | `commands.reminder.errors.*` |
| `reminders.list` | READ, DMs, private | `/reminders` (the card renders `native` rows) | — |
| `reminders.delete` | LOW, DMs, private | the *Delete* menu of `/reminders` | `not_found` |
| `transcription.transcribe` | LOW, DMs, private | *Transcribe* menu (audio), the module's button | `transcription.errors.*` |
| `translate.text` / `translate.message` | LOW, DMs, private | `/translate`, *Translate* menu | `commands.translate.errors.*` |
| `tickets.open` | MEDIUM, module `tickets` | panel buttons / menu | `modules.tickets.errors.*`, `ticket_category_needed` |
| `tickets.open_modmail` | MEDIUM, module `tickets`, humans only | the DM category picker | `modules.tickets.modmail.errors.*` |
| `tickets.close` | HIGH, always confirmed | `/ticket close` + every `close_and_offer_rating` caller | `modules.tickets.errors.*` |
| `tickets.add_participant` | HIGH | `/ticket add` | idem, `foreign_param`, `target_unknown` |
| `tickets.claim` | MEDIUM | `/ticket claim` | idem |
| `tickets.nudge` | MEDIUM | `/ticket nudge` + the *Nudge* button | idem |
| `moderation.ban` / `.kick` / `.timeout` / `.warn` | HIGH (ban: CRITICAL) | — (`/ban` and friends call `sanction_service` directly, MDY-210) | `target_*`, `hierarchy_*`, `target_administrator` |
| `moderation.unban` / `.untimeout` / `.unwarn` | HIGH (unwarn: MEDIUM) | `!unban` `!unmute` `!unwarn` | `not_banned`, `not_timed_out`, `no_warning` |
| `moderation.sanction_edit` | HIGH, permission of the sanction (checked in the handler) | *Edit case* button of a typed sanction | `member_perms`, `case_unknown`, `sanction_over`, `hierarchy_*` |
| `moderation.cases_view` / `.case_comment` / `.case_proof_add` / `.case_proof_remove` | READ / LOW / LOW / MEDIUM | `!caselist` `!note` `!proof` `!delproof` | `case_unknown`, `no_proof` |
| `moderation.clean` / `.lock` / `.unlock` / `.slowmode` | HIGH (slowmode: MEDIUM), channel permissions | — (not wired: `!clear` and friends run the slash commands) | `commands.clean.errors.*`, `commands.lock.errors.*` |

A refusal reason may be the module's own i18n key (any key, not only
`actions.reasons.*`): the human sees the message they always saw, the model
reads its English text. `tests/actions/test_module_actions.py` checks that
every migrated command names its action and calls `run_interaction`.

## Module configuration

A module that declares `CONFIG_SCHEMA` (see
[MODULE_SYSTEM.md § 3 octies](MODULE_SYSTEM.md))
**and** is listed in `services/module_config_actions.py::CONFIGURABLE` gets
three generic actions. Nothing else is needed: the actions are generated
from the schema.

| Action | Risk | What it does |
|---|---|---|
| `<module>.get_config` | READ, `sensitivity="manage_guild"` | state, supported states, the config as the schema describes it (long texts shortened to fit the 1500-character tool result), the writable fields |
| `<module>.configure` | MEDIUM (`auto_role`, `levels`: HIGH); a shade's change is **always confirmed** by the requester (the card names the module, so a tool picked by mistake never runs) | a **partial patch** (below), saved through `save_module_config`, then the module's `after_config_change` (ticket panels re-posted) |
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
  (`config_invalid`, `data.errors`) → a new `FREE_TEXT` value written by a
  shade (`ctx.via_shade`) is refused `config_text_refused` (the output
  moderation ships with Shades) → diff (`config_no_change`) → bot permissions →
  `save_module_config` (the module's `validate_config` decides:
  `config_rejected` with the module's own message in `reason_vars.error`).
- **Result**: `data.summary` is one English sentence ("Changed starboard:
  reaction_count: 3 -> 7."); `data.changes` the lines;
  `done = {"module", "changed": [fields]}`.
- **Snapshot**: `ActionResult.snapshot` → `action_runs.snapshot` (JSONB,
  never truncated, never shown to the model, cleared when the run is not
  `ok`). Format (`modules.config_schema.snapshot`):
  `{"version": 1, "kind": "module_config", "module": id, "before": <stored
  config or null>, "after": <stored config>}`; `kind: "module_state"` holds
  the two state strings. Over 64 KB: `{"too_large": true}`, no undo. The
  undo (`module_config.restore`) puts `before` back (null = never configured).

Modules with a schema: `welcome_channel`, `welcome_dm`, `auto_role`,
`starboard`, `levels`, `economy`, `adaptive_slowmode`, `music_links`, `translate_button`,
`ai_detector`, `tickets`. Everything else has no config action
(`modules.status` still lists it); `tests/actions/test_module_config_actions.py`
fails if a module without a schema ever gets a write action.

## Undo

`actions.undo(run_id)` (`actions/undo.py`) is the one entry point (later the
dashboard, and the undo button Shades puts under its logs). Human / dashboard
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
Inverses here: `module_config.restore` for every `<module>.configure` /
`set_state` (needs Manage Server, refuses when the config changed since,
`before: null` deletes the config).

A new reversible action declares `undo=` and either keeps a snapshot
(`ActionResult.snapshot`, read back by its inverse with `undo.load_run`) or
uses `undo_params="same"` with an inverse that takes the same parameters.

## Tests

`tests/actions/`: `test_spec_registry.py`, `test_guard.py`, `test_runner.py`,
`test_module_actions.py` (same result from a slash command and the shade
surface for the READ / LOW actions, Discord refusal → failed, private audit,
every migrated command names its action and calls `run_interaction`) and
`test_module_config_actions.py` (schema round trip, patch, permissions,
snapshots, same result as `/config`, undo, a shade refused without the judge
or the moderation; real `ModuleManager` and module classes from
`tests/actions/config_fakes.py`). The fakes are in `tests/actions/fakes.py`
and `tests/actions/memredis.py`.

A new action needs at least two tests:

- its permission matrix through `guard.check`;
- a failure path showing that `Forbidden` gives `failed`.

### Pending parameters are stored exactly

A confirmation or approval request keeps its parameters in `action_runs.params`
and the click re-validates them against `params_hash`. Those are stored with
`_clean(..., exact=True)`: no text truncation, nesting kept down to
`PARAM_EXACT_DEPTH` (a ticket panel holds categories). Audit rows of finished
runs keep the short form (texts cut at `PARAM_TEXT_MAX`, three levels).
