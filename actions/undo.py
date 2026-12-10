"""Undo an action run: ``actions.undo(run_id)`` (PLAN §7.5, P2-04).

An action that can be reversed declares its inverse (``ActionSpec.undo``)
and what that inverse receives (``ActionSpec.undo_params``):

- ``"same"``: the run's own parameters (``roles.assign`` ↔ ``roles.remove``,
  ``messages.pin`` ↔ ``messages.unpin``), plus ``channel_id`` when the
  inverse takes one;
- ``"run"``: only ``{"run_id": <id>}``. The inverse reads the run's
  **snapshot** (``action_runs.snapshot``) with :func:`load_run` and restores
  it (a deleted role recreated with its permissions, a module config put
  back), after checking that nobody changed the thing since.

:func:`undo` is the one entry point (the persistent button under the server
log, ``moddy:shades:undo:<run_id>``, and later the dashboard). It never
decides *who* may undo: the inverse runs through the runner like any action,
for whoever clicked, so the Guard checks their permissions and the
hierarchy where Discord checks them. It only checks the run itself:

1. it exists, in this guild, finished ``ok``, and its action has an inverse;
2. it is not itself an undo, and has not been undone already;
3. it is recent enough (:data:`UNDO_WINDOW_S`);
4. a ``"run"`` inverse needs a usable snapshot (not ``too_large``);
5. one undo at a time per run (Redis ``actions:undo:<run_id>``, fail-closed:
   two clicks must never recreate a role twice).

Not offered to the shades (``surfaces`` human / dashboard): a shade never
undoes on its own; a member clicks.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk

logger = logging.getLogger("moddy.actions.undo")

#: How long after a run its undo stays possible (PLAN §7.5 "pendant un temps
#: limité"; most restrictive reading, PLAN §19 question 25).
UNDO_WINDOW_S = 24 * 3600
#: The per-run lock (seconds): longer than the slowest inverse.
LOCK_TTL_S = 300
DB_TIMEOUT_S = 5.0
REDIS_TIMEOUT_S = 1.0
UNDO_SURFACES = frozenset({"human", "dashboard"})


class UndoParams(BaseModel):
    """What ``actions.undo`` and every ``"run"`` inverse receive."""

    model_config = {"extra": "forbid", "defer_build": True}

    run_id: int = Field(..., gt=0, description="action_runs id of the run to undo")


def lock_key(run_id: int) -> str:
    return f"actions:undo:{int(run_id)}"


def _repo(bot):
    return getattr(getattr(bot, "db", None), "actions", None)


def _when(value: Any) -> Optional[datetime]:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def within_window(row: Dict[str, Any], *, now: Optional[datetime] = None) -> bool:
    """The run finished less than :data:`UNDO_WINDOW_S` ago (unknown date = no)."""
    when = _when(row.get("resolved_at")) or _when(row.get("created_at"))
    if when is None:
        return False
    now = now or datetime.now(timezone.utc)
    return (now - when).total_seconds() <= UNDO_WINDOW_S


def usable_snapshot(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    snapshot = row.get("snapshot")
    if isinstance(snapshot, str):
        import json

        try:
            snapshot = json.loads(snapshot)
        except ValueError:
            return None
    if not isinstance(snapshot, dict) or snapshot.get("too_large"):
        return None
    return snapshot


async def load_run(ctx: ActionContext, run_id: int, action_ids: Iterable[str]
                   ) -> Tuple[Optional[Dict[str, Any]], Optional[ActionResult]]:
    """``(row, refusal)``: the finished run ``run_id`` of one of ``action_ids`` here.

    For the ``"run"`` inverses: they re-read the row themselves (nothing is
    trusted from the caller) and need its snapshot.
    """
    repo = _repo(ctx.bot)
    if repo is None:
        return None, ActionResult.failed("undo_unavailable")
    try:
        row = await asyncio.wait_for(repo.get_run(int(run_id)), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read action run %s: %s", run_id, exc)
        return None, ActionResult.failed("undo_unavailable")
    if not row or row.get("guild_id") != getattr(ctx.guild, "id", None):
        return None, ActionResult.refused("undo_unknown")
    if row.get("action_id") not in set(action_ids) or row.get("status") != "ok":
        return None, ActionResult.refused("undo_unknown")
    if usable_snapshot(row) is None:
        return None, ActionResult.refused("undo_no_snapshot")
    return row, None


def _inverse_params(spec, inverse, row: Dict[str, Any]) -> Dict[str, Any]:
    if spec.undo_params == "run":
        return {"run_id": int(row["id"])}
    params = dict(row.get("params") or {})
    fields = getattr(inverse.params, "model_fields", {})
    if "channel_id" in fields and params.get("channel_id") is None and row.get("channel_id"):
        params["channel_id"] = row["channel_id"]
    return {k: v for k, v in params.items() if k in fields}


async def _lock(bot, run_id: int) -> Optional[bool]:
    """True = ours, False = someone is undoing it, None = Redis unavailable."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return None
    try:
        got = await asyncio.wait_for(redis.set(lock_key(run_id), "1", nx=True, ex=LOCK_TTL_S),
                                     timeout=REDIS_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("undo lock unavailable: %s", exc)
        return None
    return bool(got)


async def _unlock(bot, run_id: int) -> None:
    try:
        await asyncio.wait_for(bot.redis.delete(lock_key(run_id)), timeout=REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - it expires on its own
        pass


@action("actions.undo", module=None, params=UndoParams, risk=Risk.MEDIUM,
        surfaces=UNDO_SURFACES, timeout_s=200.0)
async def undo(ctx: ActionContext, p: UndoParams) -> ActionResult:
    from actions import registry, runner

    repo = _repo(ctx.bot)
    if repo is None:
        return ActionResult.failed("undo_unavailable")
    try:
        row = await asyncio.wait_for(repo.get_run(p.run_id), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read action run %s: %s", p.run_id, exc)
        return ActionResult.failed("undo_unavailable")
    if not row or row.get("guild_id") != getattr(ctx.guild, "id", None):
        return ActionResult.refused("undo_unknown")
    spec = registry.get(row.get("action_id") or "")
    inverse = registry.get(spec.undo) if spec is not None and spec.undo else None
    if inverse is None:
        return ActionResult.refused("undo_not_supported")
    if row.get("status") != "ok":
        return ActionResult.refused("undo_not_done")
    if row.get("undo_of"):
        return ActionResult.refused("undo_of_undo")
    if not within_window(row):
        return ActionResult.refused("undo_expired", hours=UNDO_WINDOW_S // 3600)
    if spec.undo_params == "run" and usable_snapshot(row) is None:
        return ActionResult.refused("undo_no_snapshot")
    try:
        done_before = await asyncio.wait_for(repo.undone_by(p.run_id), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not check the undo of run %s: %s", p.run_id, exc)
        return ActionResult.failed("undo_unavailable")
    if done_before:
        return ActionResult.refused("undo_already")
    locked = await _lock(ctx.bot, p.run_id)
    if locked is None:
        return ActionResult.failed("undo_unavailable")
    if not locked:
        return ActionResult.refused("undo_in_progress")

    inner = replace(ctx, undo_of=int(row["id"]), origin=None, on_pending=None)
    result = await runner.run(inverse.id, inner, _inverse_params(spec, inverse, row))
    if not result.ok:
        # Nothing was undone: the next click may try again.
        await _unlock(ctx.bot, p.run_id)
        return result
    # The lock stays until it expires: the inverse's audit row (undo_of) is
    # written in the background, the lock covers the gap.
    _log(ctx, row, result)
    out = ActionResult("ok", done={"undone": int(row["id"]), "action": row.get("action_id"),
                                   "inverse": inverse.id, **(result.done or {})},
                       data=dict(result.data or {}))
    return out


def _log(ctx: ActionContext, row: Dict[str, Any], result: ActionResult) -> None:
    if ctx.guild is None:
        return
    from actions.runner import _spawn
    from serverlogs.listeners.shades import log_action_undone

    _spawn(ctx.bot, log_action_undone(
        ctx.bot, ctx.guild, action_id=row.get("action_id") or "", run_id=int(row["id"]),
        by_id=ctx.actor.id, channel_id=row.get("channel_id"), done=result.done,
        note=(result.data or {}).get("note")), f"action-undo-log-{row['id']}")


__all__ = ["UndoParams", "UNDO_WINDOW_S", "UNDO_SURFACES", "load_run", "within_window",
           "usable_snapshot", "lock_key", "undo"]
