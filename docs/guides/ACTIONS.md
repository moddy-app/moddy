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
├── policy.py        # confirmation policy, part 1: SHADES_MAX_RISK = LOW
├── runner.py        # run(): the only execution path + audit
├── builtin.py       # server.info, modules.status
└── adapters/
    ├── ai_tools.py  # ActionSpec → ToolSpec, ToolCall → run(), result → tool message
    └── slash.py     # run_from_interaction(interaction, action_id, **params)
```

`actions/` never imports `shades/`. The shades' own actions live in
`shades/native_actions.py`.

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
| `params` | a Pydantic 2 model. It gives the JSON Schema for the model and validates every call |
| `risk` | `READ`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL` (PLAN §6.2) |
| `member_perms` / `bot_perms` | Discord permission flag names of **whoever asks** / of the bot |
| `scope` | `"channel"` or `"guild"`: where Discord checks those permissions (rule 12, `docs/guides/DISCORD_PERMISSIONS.md`) |
| `targets` | parameter names that hold a member / role id: hierarchy and origin checks |
| `sensitivity` | permission needed to **see** the result (PLAN §8.8); `None` = anyone |
| `surfaces` | subset of `{"human", "shade", "dashboard"}` |
| `initiative` | the only writes a turn with no requester may run (PLAN §7.2) |
| `undo` | id of the inverse action (P2-04) |
| `keywords` | for `select_relevant` (PLAN §14.2) |
| `timeout_s` | the runner stops the handler after this (default 10 s) |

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
2. Pydantic validation. Errors are returned in `result.data["errors"]`;
3. the **Guard**;
4. the **policy**;
5. **simulation**: a write in a module in `simulation` (or with
   `ctx.simulation`) is not run. It returns `status="simulated"` with
   `data["would"]`;
6. the handler, bounded by `timeout_s`;
7. **audit**: one `action_runs` row per call, refusals included, written in
   the background. For a write a shade really did, a server log
   `shades.action_run` too.

`ActionResult.status` is one of `ok`, `refused`, `failed` or `simulated`.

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
   - targets are resolved by **id only**, never guessed (`target_unknown`);
   - never the owner (`target_owner`), never the bot (`target_bot`), never
     oneself for `HIGH`+ (`target_self`);
   - the requester's highest role must be above the target, the owner excepted
     (`hierarchy_member`);
   - the bot's highest role must be above it too (`hierarchy_bot`).
6. `foreign_param`: a `targets` value found only in content the requester did
   not write (`ctx.origin(value) == "other"`). The result carries
   `manipulation=True`, and a shade reports it to `shades/abuse.py`.
7. `read_only` and `initiative`: no write in a read-only turn, and no write
   without a requester unless the action is declared `initiative=True`.

`check_static` (checks 1 to 4 and 7) needs no parameters. It is also what
`registry.available_for` uses, so the model is never shown an action it
cannot call (PLAN §8.4 d).

### Policy (`actions/policy.py`)

Part 1: `READ` and `LOW` run without confirmation. Above that, the shade
surface is refused (`SHADES_MAX_RISK = Risk.LOW`). Humans keep today's
behaviour. **P2-01 replaces `policy.decide(spec, ctx)`**: that is where the
isolated judge, the server's confirmation policy and delegation plug in.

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

## Tests

- `tests/actions/`: `test_spec_registry.py`, `test_guard.py`,
  `test_runner.py` and `test_ai_tools_adapter.py`. The fakes are in
  `tests/actions/fakes.py`.
- `tests/shades/`: `test_native_actions.py` and `test_brain_actions.py` (the
  tool loop inside a real shade turn).

A new action needs at least two tests:

- its permission matrix through `guard.check`;
- a failure path showing that `Forbidden` gives `failed`.
