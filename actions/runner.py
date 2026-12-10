"""The single execution path of every action (PLAN §6.3, RL-11, P1-08).

:func:`run` never raises. In order:

1. the action exists and its module is active;
2. Pydantic validation (errors are returned, readable by the model);
3. the Guard (``actions/guard.py``);
4. the policy (``actions/policy.py``);
5. simulation: a write in a module in ``simulation`` (or ``ctx.simulation``)
   is not executed: ``status="simulated"`` with what would have been done;
6. the handler, bounded by ``spec.timeout_s``. ``discord.Forbidden`` /
   ``NotFound`` / ``HTTPException``, a timeout or any error give
   ``status="failed"``: an action Discord refused is **never** reported as
   done (rule 13);
7. audit: one ``action_runs`` row per call, refusals included (background),
   and a server log ``shades.action_run`` for a write a shade really did.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

import discord
from pydantic import ValidationError

from actions import guard, policy, registry
from actions.spec import ActionContext, ActionResult, ActionSpec

logger = logging.getLogger("moddy.actions.runner")

PARAM_TEXT_MAX = 300
_SECRET_WORDS = ("token", "secret", "password", "api_key", "apikey")


def _clean(value: Any, depth: int = 0) -> Any:
    """JSON-safe, truncated, without secrets (stored in ``action_runs.params``)."""
    if depth > 3:
        return "…"
    if isinstance(value, dict):
        return {str(k): ("[redacted]" if any(w in str(k).lower() for w in _SECRET_WORDS)
                         else _clean(v, depth + 1)) for k, v in list(value.items())[:30]}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_clean(v, depth + 1) for v in list(value)[:30]]
    if isinstance(value, str):
        return value if len(value) <= PARAM_TEXT_MAX else value[: PARAM_TEXT_MAX - 1] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean(str(value), depth + 1)


def _validation_errors(exc: ValidationError) -> list:
    return [{"field": ".".join(str(p) for p in err.get("loc", ())) or "params",
             "error": err.get("msg", "invalid")} for err in exc.errors()[:10]]


def describe(spec: ActionSpec, params) -> Dict[str, Any]:
    """What the action would do: its id and its parameters (simulation, audit)."""
    dumped = params.model_dump(mode="json") if params is not None else {}
    return {"action": spec.id, "params": _clean(dumped)}


async def run(action_id: str, ctx: ActionContext, raw_params: Optional[dict] = None
              ) -> ActionResult:
    """Run ``action_id`` for ``ctx`` with ``raw_params``. Never raises."""
    spec = registry.get(action_id)
    params = None
    if spec is None:
        result = ActionResult.refused("unknown_action")
    else:
        try:
            result, params = await _run(spec, ctx, raw_params or {})
        except Exception:  # noqa: BLE001 - the runner contains everything
            logger.exception("Action %s crashed outside its handler", action_id)
            result = ActionResult.failed("internal")
    result.action_id = action_id
    result.risk = int(spec.risk) if spec is not None else None
    if result.status != "ok":
        result.done = {}
    _audit(ctx, spec, action_id, raw_params, params, result)
    return result


async def _run(spec: ActionSpec, ctx: ActionContext, raw: dict):
    if guard.module_state(ctx, spec.module) is None:
        return ActionResult.refused("module_inactive", module=spec.module or ""), None
    try:
        params = spec.params.model_validate(raw)
    except ValidationError as exc:
        refusal = ActionResult.refused("invalid_params")
        refusal.data = {"errors": _validation_errors(exc)}
        return refusal, None
    refusal = guard.check(spec, ctx, params)
    if refusal is not None:
        return refusal, params
    refusal = policy.decide(spec, ctx)
    if refusal is not None:
        return refusal, params
    if spec.writes and (ctx.simulation or guard.module_state(ctx, spec.module) == guard.SIMULATION):
        would = describe(spec, params)
        return ActionResult("simulated", data={"would": would}, done={}), params
    if spec.handler is None:
        return ActionResult.failed("internal"), params
    try:
        result = await asyncio.wait_for(spec.handler(ctx, params), timeout=spec.timeout_s)
    except asyncio.TimeoutError:
        return ActionResult.failed("timeout"), params
    except discord.Forbidden:
        return ActionResult.failed("discord_forbidden"), params
    except discord.NotFound:
        return ActionResult.failed("discord_not_found"), params
    except discord.HTTPException:
        return ActionResult.failed("discord_error"), params
    except Exception:  # noqa: BLE001
        logger.exception("Action %s failed", spec.id)
        return ActionResult.failed("internal"), params
    if not isinstance(result, ActionResult):
        logger.warning("Action %s returned %r, not an ActionResult", spec.id, type(result))
        return ActionResult.failed("internal"), params
    return result, params


# --------------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------------- #

def _spawn(bot, coro, name: str) -> None:
    from utils import background

    spawn = getattr(bot, "spawn", None) or background.spawn
    try:
        spawn(coro, name=name)
    except Exception:  # noqa: BLE001
        coro.close()


def _audit(ctx: ActionContext, spec: Optional[ActionSpec], action_id: str, raw_params,
           params, result: ActionResult) -> None:
    repo = getattr(getattr(ctx.bot, "db", None), "actions", None)
    stored_params = (_clean(params.model_dump(mode="json")) if params is not None
                     else _clean(raw_params or {}))
    if repo is not None:
        row = dict(
            action_id=action_id, guild_id=getattr(ctx.guild, "id", None),
            channel_id=getattr(ctx.channel, "id", None), actor_id=ctx.actor.id,
            surface=ctx.actor.surface, via_shade=ctx.via_shade, turn_id=ctx.turn_id,
            risk=result.risk, params=stored_params, status=result.status,
            refusal_reason=result.reason_code if result.status != "ok" else None,
            result=_clean({"done": result.done, "data": result.data}))

        async def _write():
            try:
                await repo.insert_run(**row)
            except Exception as exc:  # noqa: BLE001
                logger.warning("action_runs write failed (%s): %s", action_id, exc)

        _spawn(ctx.bot, _write(), f"action-run-{action_id}")
    if (result.ok and spec is not None and spec.writes and ctx.via_shade
            and ctx.guild is not None):
        from serverlogs.listeners.shades import log_action_run

        _spawn(ctx.bot, log_action_run(ctx.bot, ctx.guild, action_id=action_id,
                                       shade=ctx.via_shade, requester_id=ctx.actor.id,
                                       channel_id=getattr(ctx.channel, "id", None),
                                       done=result.done),
               f"action-log-{action_id}")
