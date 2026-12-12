"""The single execution path of every action (PLAN §6.3, §7, RL-11, P1-08, P2-01).

:func:`run` never raises. In order:

1. the action exists and its module is active;
2. the Guard's static checks (surface, permissions, read-only, initiative).
   A shade's requester without the permissions: an **approval request**
   when the server allows delegation (PLAN §7.7), otherwise a refusal;
3. Pydantic validation (errors are returned, readable by the model);
4. targets: a target found only in someone else's words (§8.4 e) asks the
   requester to **confirm** a shade's write (a refusal elsewhere); then
   hierarchy and resolution;
5. the surface's risk ceiling (``policy.max_risk_for``);
6. simulation: a write in a module in ``simulation`` (or ``ctx.simulation``)
   is not executed: ``status="simulated"`` with what would have been done;
7. the per-requester limit of sensitive actions (``>= HIGH``);
8. the **isolated judge** (``actions/judge.py``) at or above the server's
   ``judge_threshold``: ``deny`` → refused, judge down → refused
   (fail-closed), ``confirm`` → the requester confirms;
9. the server's confirmation mode (``actions/policy.py``);
10. the handler, bounded by ``spec.timeout_s``. ``discord.Forbidden`` /
    ``NotFound`` / ``HTTPException``, a timeout or any error give
    ``status="failed"``: an action Discord refused is **never** reported as
    done (rule 13);
11. audit: one ``action_runs`` row per call, refusals included (background),
    and a server log for a write a shade really did.

A confirmation or an approval request (``status="pending"``) writes its row
**now** (its id is in the buttons' custom ids), then
``ActionContext.on_pending`` posts the card. :func:`resume` runs it later,
from that row only: the parameters are re-read from the database, checked
against ``params_hash``, and the Guard runs again for whoever clicked or
approved. :func:`decline` closes it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord
from pydantic import ValidationError

from actions import guard, judge, policy, registry
from actions.spec import ActionContext, ActionResult, ActionSpec, Actor

logger = logging.getLogger("moddy.actions.runner")

#: Nesting kept in a pending request's parameters (panels > categories > fields).
PARAM_EXACT_DEPTH = 8
PARAM_TEXT_MAX = 300
_SECRET_WORDS = ("token", "secret", "password", "api_key", "apikey")
DB_TIMEOUT_S = 5.0

CONFIRMATION = "confirmation"
APPROVAL = "approval"
PENDING_STATUS = {CONFIRMATION: "pending_confirmation", APPROVAL: "pending_approval"}


def _clean(value: Any, depth: int = 0, *, exact: bool = False) -> Any:
    """JSON-safe, truncated, without secrets (stored in ``action_runs.params``).

    ``exact``: the parameters of a pending request, run as stored once the
    card is clicked (their hash is checked): never truncated, only bounded by
    a deeper nesting limit (a ticket panel holds categories).
    """
    if depth > (PARAM_EXACT_DEPTH if exact else 3):
        return "…"
    cap = None if exact else 30
    if isinstance(value, dict):
        return {str(k): ("[redacted]" if any(w in str(k).lower() for w in _SECRET_WORDS)
                         else _clean(v, depth + 1, exact=exact))
                for k, v in list(value.items())[:cap]}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_clean(v, depth + 1, exact=exact) for v in list(value)[:cap]]
    if isinstance(value, str):
        if exact or len(value) <= PARAM_TEXT_MAX:
            return value
        return value[: PARAM_TEXT_MAX - 1] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean(str(value), depth + 1, exact=exact)


def _redact(value: Any) -> Any:
    """Every text replaced by its length (``ActionSpec.private_content``, P2-02)."""
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, str):
        return f"[{len(value)} chars]"
    return value


def _validation_errors(exc: ValidationError) -> list:
    return [{"field": ".".join(str(p) for p in err.get("loc", ())) or "params",
             "error": err.get("msg", "invalid")} for err in exc.errors()[:10]]


def describe(spec: ActionSpec, params) -> Dict[str, Any]:
    """What the action would do: its id and its parameters (simulation, audit)."""
    dumped = params.model_dump(mode="json") if params is not None else {}
    return {"action": spec.id, "params": _clean(dumped)}


def effective_spec(spec: ActionSpec, params, ctx: Optional[ActionContext] = None) -> ActionSpec:
    """``spec`` with the risk of these exact parameters (``ActionSpec.risk_for``, P2-04).

    Never lower than the declared risk; a ``risk_for`` that fails counts as
    ``CRITICAL`` (unsure = the most guarded path). A run raised to
    ``CRITICAL`` is also always confirmed, like the actions declared
    ``CRITICAL`` (an @everyone overwrite, a staff role, a dangerous grant).
    """
    from dataclasses import replace

    from actions.spec import Risk

    if spec.risk_for is None or params is None:
        return spec
    try:
        risk = Risk(max(int(spec.risk), int(spec.risk_for(ctx, params))))
    except Exception:  # noqa: BLE001
        logger.exception("risk_for of %s failed", spec.id)
        risk = Risk.CRITICAL
    if risk == spec.risk:
        return spec
    return replace(spec, risk=risk, always_confirm=spec.always_confirm or risk >= Risk.CRITICAL)


def params_hash(action_id: str, params) -> str:
    """Stable hash of an action and its exact parameters (a request must not change)."""
    dumped = params.model_dump(mode="json") if hasattr(params, "model_dump") else (params or {})
    canonical = json.dumps({"action": action_id, "params": dumped}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def audit_reason(ctx: ActionContext) -> str:
    """The Discord audit log reason of a shade's action (PLAN §7.5, §7.7).

    "Requested by 123 via moddy", or "Requested by 123, approved by 456, via
    moddy". Ids, not names (a name can be changed to anything). Handlers pass
    it as ``reason=`` to the Discord call.
    """
    shade = ctx.via_shade or "moddy"
    if ctx.requested_by is not None and ctx.requested_by != ctx.actor.id:
        return f"Requested by {ctx.requested_by}, approved by {ctx.actor.id}, via {shade}"
    return f"Requested by {ctx.actor.id} via {shade}"


# --------------------------------------------------------------------------- #
# Pending requests
# --------------------------------------------------------------------------- #

@dataclass
class PendingRequest:
    """What ``ActionContext.on_pending`` gets to post (P2-01)."""

    kind: str                       # confirmation | approval
    run_id: int
    spec: ActionSpec
    params: Dict[str, Any]          # dumped, resolved
    ctx: ActionContext
    expires_at: datetime
    #: Why: ``mode`` / ``always`` / ``foreign_param`` / ``judge_unsure`` for a
    #: confirmation, ``member_perms`` for an approval.
    reasons: List[str] = field(default_factory=list)
    #: The permissions the requester lacks (approval).
    missing: List[str] = field(default_factory=list)


def _repo(bot):
    return getattr(getattr(bot, "db", None), "actions", None)


async def _create_pending(kind: str, spec: ActionSpec, ctx: ActionContext, params, *,
                          reasons: List[str], missing: List[str] = (),
                          verdict: Optional[judge.JudgeVerdict] = None) -> ActionResult:
    repo = _repo(ctx.bot)
    if repo is None or ctx.on_pending is None or ctx.actor.id is None or ctx.channel is None:
        return ActionResult.refused("confirmation_unavailable")
    if kind == APPROVAL:
        try:
            open_one = await asyncio.wait_for(
                repo.open_request_of(getattr(ctx.guild, "id", None), ctx.actor.id),
                timeout=DB_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not read open requests: %s", exc)
            return ActionResult.refused("confirmation_unavailable")
        if open_one:
            return ActionResult.refused("approval_pending")
    ttl = policy.CONFIRM_TTL_S if kind == CONFIRMATION else policy.APPROVAL_TTL_S
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    dumped = params.model_dump(mode="json")
    try:
        run_id = await asyncio.wait_for(repo.insert_run(
            action_id=spec.id, guild_id=getattr(ctx.guild, "id", None),
            channel_id=getattr(ctx.channel, "id", None), actor_id=ctx.actor.id,
            surface=ctx.actor.surface, via_shade=ctx.via_shade, turn_id=ctx.turn_id,
            risk=int(spec.risk), params=_clean(dumped, exact=True), status=PENDING_STATUS[kind],
            refusal_reason=None, result=None, requested_by=ctx.actor.id,
            expires_at=expires_at, params_hash=params_hash(spec.id, params),
            judge_verdict=verdict.decision if verdict else None,
            judge_reason=verdict.reason if verdict else None,
            confirmation=",".join(reasons) or None), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - no row, no request (it could never be resumed)
        logger.warning("could not store a %s request for %s: %s", kind, spec.id, exc)
        return ActionResult.refused("confirmation_unavailable")
    request = PendingRequest(kind=kind, run_id=int(run_id), spec=spec, params=dumped, ctx=ctx,
                             expires_at=expires_at, reasons=list(reasons), missing=list(missing))
    try:
        posted = bool(await ctx.on_pending(request))
    except Exception:  # noqa: BLE001
        logger.exception("on_pending failed for %s", spec.id)
        posted = False
    if not posted:
        await _finish(ctx.bot, request.run_id, "failed", refusal_reason="confirmation_unavailable")
        refusal = ActionResult.refused("confirmation_unavailable")
        refusal.run_id = request.run_id
        return refusal
    code = "approval_requested" if kind == APPROVAL else "confirmation_requested"
    result = ActionResult("pending", reason=f"actions.reasons.{code}",
                          data={"pending": kind, "run_id": request.run_id,
                                "expires_in_minutes": ttl // 60,
                                "note": ("Nothing is done yet. A member with the rights must "
                                         "approve the request posted in the channel."
                                         if kind == APPROVAL else
                                         "Nothing is done yet. The requester must confirm with "
                                         "the button posted in the channel.")})
    result.run_id = request.run_id
    return result


async def _finish(bot, run_id: int, status: str, *, result: Any = None,
                  refusal_reason: Optional[str] = None, approved_by: Optional[int] = None,
                  confirmed_by: Optional[int] = None,
                  snapshot: Optional[Dict[str, Any]] = None) -> None:
    repo = _repo(bot)
    if repo is None:
        return
    extra = {"snapshot": snapshot} if snapshot is not None else {}
    try:
        await asyncio.wait_for(repo.finish_run(
            run_id, status=status, result=result, refusal_reason=refusal_reason,
            approved_by=approved_by, confirmed_by=confirmed_by, **extra), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not close action run %s: %s", run_id, exc)


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #

async def run(action_id: str, ctx: ActionContext, raw_params: Optional[dict] = None
              ) -> ActionResult:
    """Run ``action_id`` for ``ctx`` with ``raw_params``. Never raises."""
    spec = registry.get(action_id)
    params = None
    verdict = None
    if spec is None:
        result = ActionResult.refused("unknown_action")
    else:
        try:
            result, params, verdict = await _run(spec, ctx, raw_params or {})
        except Exception:  # noqa: BLE001 - the runner contains everything
            logger.exception("Action %s crashed outside its handler", action_id)
            result = ActionResult.failed("internal")
        # The risk of these exact parameters (a mass mention, P2-04).
        spec = effective_spec(spec, params, ctx)
    result.action_id = action_id
    result.risk = int(spec.risk) if spec is not None else None
    if result.status != "ok":
        result.done = {}
        result.snapshot = None
    if result.run_id is None:
        _audit(ctx, spec, action_id, raw_params, params, result, verdict)
    return result


async def warm_targets(spec: ActionSpec, ctx: ActionContext, params) -> None:
    """Put every target member in the guild's member cache before the Guard.

    Moddy does not chunk members at startup (``config.CHUNK_GUILDS_AT_STARTUP``):
    ``guild.get_member()`` only knows members it has seen since the last
    restart. The Guard (pure, synchronous) and the handlers resolve targets
    from that cache, so a real member it had not seen yet was refused as
    ``target_unknown``. One REST call per uncached target; a member found is
    kept in the cache, so the Guard and the handler see the same object.
    Anything that fails leaves the cache as it was: the Guard then refuses.
    """
    guild = ctx.guild
    fetch = getattr(guild, "fetch_member", None)
    add = getattr(guild, "_add_member", None)
    if params is None or not callable(fetch) or not callable(add):
        return
    for name in spec.targets:
        for value in guard._values(params, name):
            target_id = guard._as_id(value)
            if target_id is None or guard._resolve(guild, target_id) is not None:
                continue
            if target_id in (getattr(guild, "owner_id", None),
                             getattr(getattr(guild, "me", None), "id", None)):
                continue
            try:
                member = await fetch(target_id)
            except discord.NotFound:
                continue        # not a member (or a role / channel id)
            except Exception as exc:  # noqa: BLE001 - the Guard refuses instead
                logger.info("target fetch failed for %s in %s: %s", target_id,
                            getattr(guild, "id", "?"), exc)
                continue
            if member is not None:
                add(member)


#: How long the gateway member search may take when looking for homonyms.
HOMONYM_TIMEOUT_S = 3.0
HOMONYM_SHOWN = 5


def _fold(text: Optional[str]) -> str:
    return (text or "").strip().casefold()


def _designated(ctx: ActionContext, member) -> bool:
    """Did the requester point at this member without a doubt: a mention, the
    id, the username (unique on Discord), or a reply to their message?"""
    if ctx.reply_author_id is not None and ctx.reply_author_id == member.id:
        return True
    text = ctx.request_text or ""
    if str(member.id) in text:                      # <@id>, <@!id> or the bare id
        return True
    username = _fold(getattr(member, "name", None))
    return bool(username) and re.search(
        rf"(?<![\w.]){re.escape(username)}(?![\w.])", _fold(text)) is not None


def _same_name(other, name: str) -> bool:
    return name in (_fold(getattr(other, "display_name", None)), _fold(getattr(other, "name", None)),
                    _fold(getattr(other, "nick", None)), _fold(getattr(other, "global_name", None)))


async def _homonyms(guild, member) -> list:
    """Other members called like ``member`` (display name, nickname, global
    name or username, case ignored): the cache, then Discord's member search."""
    name = _fold(getattr(member, "display_name", None) or getattr(member, "name", None))
    if not name:
        return []
    cached = getattr(guild, "members", None) or ()
    if isinstance(cached, dict):
        cached = cached.values()
    found = {m.id: m for m in cached if m.id != member.id and _same_name(m, name)}
    query = getattr(guild, "query_members", None)
    if callable(query):
        try:
            matches = await asyncio.wait_for(
                query(query=getattr(member, "display_name", None) or member.name, limit=10,
                      cache=False), timeout=HOMONYM_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the cache alone decides then
            logger.info("homonym search failed in %s: %s", getattr(guild, "id", "?"), exc)
            matches = []
        for other in matches or ():
            if other.id != member.id and _same_name(other, name):
                found.setdefault(other.id, other)
    return list(found.values())


def _who(member) -> dict:
    return {"id": member.id, "display_name": getattr(member, "display_name", None) or member.name,
            "username": getattr(member, "name", None)}


async def ambiguous_target(spec: ActionSpec, ctx: ActionContext, params) -> Optional[ActionResult]:
    """A shade names members by what the requester typed: when another member
    goes by the same name and the requester did not point at one of them
    without a doubt, nothing runs (``target_ambiguous``) and the shade asks."""
    if ctx.actor.surface != "shade" or params is None or ctx.guild is None:
        return None
    for name in spec.targets:
        for value in guard._values(params, name):
            target_id = guard._as_id(value)
            getter = getattr(ctx.guild, "get_member", None)
            member = getter(target_id) if target_id is not None and callable(getter) else None
            if member is None or member.id == ctx.actor.id or _designated(ctx, member):
                continue
            others = await _homonyms(ctx.guild, member)
            if others:
                refusal = ActionResult.refused(
                    "target_ambiguous", param=name,
                    name=getattr(member, "display_name", None) or member.name)
                refusal.data = {"same_name": [_who(m) for m in [member, *others][:HOMONYM_SHOWN]]}
                return refusal
    return None


async def _run(spec: ActionSpec, ctx: ActionContext, raw: dict):
    if guard.module_state(ctx, spec.module) is None:
        return ActionResult.refused("module_inactive", module=spec.module or ""), None, None
    delegated = False
    missing: List[str] = []
    static = guard.check_static(spec, ctx)
    if static is not None:
        if (static.reason_code == "member_perms" and policy.can_delegate(spec, ctx)
                and guard.check_static(spec, ctx, skip_member_perms=True) is None):
            delegated = True
            missing = list(static.reason_vars.get("permissions") or [])
        else:
            return static, None, None
    try:
        params = spec.params.model_validate(raw)
    except ValidationError as exc:
        refusal = ActionResult.refused("invalid_params")
        refusal.data = {"errors": _validation_errors(exc)}
        return refusal, None, None
    spec = effective_spec(spec, params, ctx)
    # The channel named by the parameters (P2-04): permissions where Discord
    # checks them. A requester without them there may still ask an approver.
    refusal = guard.check_channel(spec, ctx, params, skip_member_perms=delegated)
    if refusal is not None:
        if (not delegated and refusal.reason_code == "member_perms"
                and policy.can_delegate(spec, ctx)
                and guard.check_channel(spec, ctx, params, skip_member_perms=True) is None):
            delegated = True
            missing = list(refusal.reason_vars.get("permissions") or [])
        else:
            return refusal, params, None

    confirm_reasons: List[str] = []
    foreign = guard.foreign_targets(spec, ctx, params)
    if foreign:
        if spec.writes and policy.guarded(ctx) and ctx.on_pending is not None:
            confirm_reasons.append("foreign_param")
        else:
            refusal = ActionResult.refused("foreign_param", param=foreign[0])
            refusal.manipulation = True
            return refusal, params, None
    await warm_targets(spec, ctx, params)
    refusal = guard.check_targets(spec, ctx, params, skip_member_hierarchy=delegated)
    if refusal is not None:
        return refusal, params, None
    refusal = await ambiguous_target(spec, ctx, params)
    if refusal is not None:
        return refusal, params, None
    refusal = policy.decide(spec, ctx)
    if refusal is not None:
        return refusal, params, None
    if spec.writes and (ctx.simulation or guard.module_state(ctx, spec.module) == guard.SIMULATION):
        would = describe(spec, params)
        return ActionResult("simulated", data={"would": would}, done={}), params, None
    refusal = await policy.take_sensitive_slot(ctx, spec)
    if refusal is not None:
        return refusal, params, None

    verdict = None
    if policy.needs_judge(spec, ctx):
        verdict = await _judge(spec, ctx, params)
        if verdict.error:
            return ActionResult.refused("judge_unavailable"), params, verdict
        if verdict.decision == judge.DENY:
            refusal = ActionResult.refused("judge_denied")
            refusal.manipulation = verdict.manipulation
            refusal.data = {"judge": verdict.reason}
            return refusal, params, verdict
        if verdict.decision == judge.CONFIRM:
            confirm_reasons.append("judge_unsure")

    if delegated:
        return (await _create_pending(APPROVAL, spec, ctx, params, reasons=["member_perms"],
                                      missing=missing, verdict=verdict), params, verdict)
    if spec.always_confirm and policy.guarded(ctx):
        # A shade's request only: a human in a slash command or on a button
        # asked for it themselves and never gets a confirmation (P2-01 rule,
        # enforced here since P2-02 declares the first always_confirm action).
        confirm_reasons.append("always")
    elif policy.needs_confirmation(spec, ctx):
        confirm_reasons.append("mode")
    if confirm_reasons:
        return (await _create_pending(CONFIRMATION, spec, ctx, params, reasons=confirm_reasons,
                                      verdict=verdict), params, verdict)
    return await _execute(spec, ctx, params), params, verdict


async def _judge(spec: ActionSpec, ctx: ActionContext, params) -> judge.JudgeVerdict:
    from contextlib import nullcontext

    span = ctx.trace("judge") if ctx.trace is not None else nullcontext()
    with span as traced:
        verdict = await judge.judge_action(spec, ctx, params)
        if traced is not None:
            try:
                traced.set(decision=verdict.decision, error=verdict.error,
                           manipulation=verdict.manipulation, action=spec.id)
            except Exception:  # noqa: BLE001
                pass
    return verdict


async def _execute(spec: ActionSpec, ctx: ActionContext, params) -> ActionResult:
    if spec.handler is None:
        return ActionResult.failed("internal")
    try:
        result = await asyncio.wait_for(spec.handler(ctx, params), timeout=spec.timeout_s)
    except asyncio.TimeoutError:
        return _with_error(ActionResult.failed("timeout"),
                           {"source": "moddy", "stopped_after_s": spec.timeout_s})
    except discord.HTTPException as exc:
        code = ("discord_forbidden" if isinstance(exc, discord.Forbidden)
                else "discord_not_found" if isinstance(exc, discord.NotFound)
                else "discord_error")
        return _with_error(ActionResult.failed(code), discord_error(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Action %s failed", spec.id)
        return _with_error(ActionResult.failed("internal"), moddy_bug(exc))
    if not isinstance(result, ActionResult):
        logger.warning("Action %s returned %r, not an ActionResult", spec.id, type(result))
        return _with_error(ActionResult.failed("internal"),
                           {"source": "moddy_bug", "type": "bad_result"})
    return result


#: The repository root: a bug's location is given relative to it.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _with_error(result: ActionResult, error: Dict[str, Any]) -> ActionResult:
    result.data = {**(result.data or {}), "error": error}
    return result


def discord_error(exc: "discord.HTTPException") -> Dict[str, Any]:
    """Exactly what Discord answered: HTTP status, its error code and message
    (e.g. 403 / 50013 / "Missing Permissions"), so the shade can say it."""
    text = str(getattr(exc, "text", "") or "").strip()
    return {"source": "discord", "http_status": getattr(exc, "status", None),
            "discord_code": getattr(exc, "code", None) or None,
            "discord_message": text[:200] or None}


def moddy_bug(exc: BaseException) -> Dict[str, Any]:
    """A crash in Moddy's own code: the exception type and where it happened,
    never its message (it may hold internal data, RL-05)."""
    where = None
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    if tb is not None:
        path = os.path.abspath(tb.tb_frame.f_code.co_filename)
        short = (os.path.relpath(path, _ROOT) if path.startswith(_ROOT + os.sep)
                 else os.path.basename(path))
        where = f"{short}:{tb.tb_lineno}"
    return {"source": "moddy_bug", "type": type(exc).__name__, "where": where}


# --------------------------------------------------------------------------- #
# Resume / decline a pending request
# --------------------------------------------------------------------------- #

def _expired(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    expires = row.get("expires_at")
    if expires is None:
        return False
    if isinstance(expires, str):
        try:
            expires = datetime.fromisoformat(expires)
        except ValueError:
            return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) >= expires


@dataclass
class Resolution:
    """What :func:`resume` / :func:`decline` did, for the card that was clicked."""

    result: ActionResult
    row: Optional[Dict[str, Any]] = None
    #: The request is closed (done, failed, declined, expired): the card can
    #: lose its buttons. False: refused for THIS clicker only, it stays open.
    closed: bool = False


async def load_pending(bot, run_id: int, kind: str, guild_id: Optional[int]):
    repo = _repo(bot)
    if repo is None:
        return None, ActionResult.refused("confirmation_unavailable")
    try:
        row = await asyncio.wait_for(repo.get_run(int(run_id)), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read action run %s: %s", run_id, exc)
        return None, ActionResult.refused("confirmation_unavailable")
    if not row or row.get("guild_id") != guild_id:
        return None, ActionResult.refused("request_gone")
    if row.get("status") != PENDING_STATUS[kind]:
        return row, ActionResult.refused("already_handled")
    return row, None


def _resumed_ctx(ctx: ActionContext, row: Dict[str, Any], kind: str) -> ActionContext:
    ctx.via_shade = row.get("via_shade") or ctx.via_shade
    ctx.turn_id = row.get("turn_id") or ctx.turn_id
    if kind == APPROVAL:
        ctx.requested_by = row.get("requested_by") or row.get("actor_id")
    ctx.origin = None          # every parameter is in the stored row, seen on the card
    ctx.on_pending = None      # a resumed request never asks again
    return ctx


async def resume(run_id: int, ctx: ActionContext, *, kind: str) -> Resolution:
    """Run the pending request ``run_id`` for ``ctx.actor`` (who clicked / approved).

    Confirmation: ``ctx.actor`` must be the requester. Approval: anyone but
    the requester who passes the **full** Guard as if they had asked, plus
    the server's ``approvers`` rule. The judge is not asked again: the
    request was judged when it was made, and the approval itself is checked
    by :mod:`shades.delegation` (reply) or is a click (button). Never raises.
    """
    try:
        return await _resume(run_id, ctx, kind=kind)
    except Exception:  # noqa: BLE001
        logger.exception("resume of action run %s crashed", run_id)
        return Resolution(ActionResult.failed("internal"))


async def _resume(run_id: int, ctx: ActionContext, *, kind: str) -> Resolution:
    row, refusal = await load_pending(ctx.bot, run_id, kind, getattr(ctx.guild, "id", None))
    if refusal is not None:
        return Resolution(refusal, row, closed=refusal.reason_code == "already_handled")
    spec = registry.get(row["action_id"])
    requester = row.get("requested_by") or row.get("actor_id")
    clicker = ctx.actor.id
    if kind == CONFIRMATION and clicker != requester:
        return Resolution(ActionResult.refused("not_requester"), row)
    # The requester clicking their own approval card: allowed only when they
    # now pass the full Guard themselves (they hold the rights, e.g. the
    # request was made while their member object was not resolved). Without
    # the rights, an approval can never be self-granted.
    self_approval = kind == APPROVAL and clicker == requester
    if _expired(row):
        await _claim_and_close(ctx.bot, row, kind, "expired", "request_expired")
        return Resolution(ActionResult.refused("request_expired"), row, closed=True)
    if spec is None:
        await _claim_and_close(ctx.bot, row, kind, "failed", "unknown_action")
        return Resolution(ActionResult.refused("unknown_action"), row, closed=True)
    try:
        params = spec.params.model_validate(row.get("params") or {})
    except ValidationError:
        await _claim_and_close(ctx.bot, row, kind, "failed", "request_changed")
        return Resolution(ActionResult.refused("request_changed"), row, closed=True)
    spec = effective_spec(spec, params, ctx)
    if row.get("params_hash") and row["params_hash"] != params_hash(spec.id, params):
        await _claim_and_close(ctx.bot, row, kind, "failed", "request_changed")
        return Resolution(ActionResult.refused("request_changed"), row, closed=True)
    ctx = _resumed_ctx(ctx, row, kind)
    await warm_targets(spec, ctx, params)
    if self_approval:
        # Someone who may run it directly needs no approver role.
        if guard.check(spec, ctx, params) is not None:
            return Resolution(ActionResult.refused("self_approval"), row)
    elif kind == APPROVAL and not policy.approver_allowed(ctx.actor.member, ctx):
        return Resolution(ActionResult.refused("approver_role"), row)
    refusal = guard.check(spec, ctx, params) or policy.decide(spec, ctx)
    if refusal is not None:
        # This clicker may not run it; the request stays open for someone who may.
        return Resolution(refusal, row)
    claimed = await _claim(ctx.bot, row["id"], PENDING_STATUS[kind])
    if claimed is None:
        return Resolution(ActionResult.refused("already_handled"), row, closed=True)
    if spec.writes and (ctx.simulation or guard.module_state(ctx, spec.module) == guard.SIMULATION):
        result = ActionResult("simulated", data={"would": describe(spec, params)})
    else:
        result = (await policy.take_sensitive_slot(ctx, spec)
                  if kind == APPROVAL else None) or await _execute(spec, ctx, params)
    result.action_id = spec.id
    result.risk = int(spec.risk)
    result.run_id = row["id"]
    if result.status != "ok":
        result.done = {}
        result.snapshot = None
    await _finish(ctx.bot, row["id"], result.status, result=_clean(
        {"done": result.done, "data": result.data}), snapshot=result.snapshot,
        refusal_reason=result.reason_code if result.status != "ok" else None,
        approved_by=clicker if kind == APPROVAL else None,
        confirmed_by=clicker if kind == CONFIRMATION else None)
    _log_resolution(ctx, spec, row, kind, result)
    return Resolution(result, row, closed=True)


async def decline(run_id: int, ctx: ActionContext, *, kind: str) -> Resolution:
    """Close a pending request without running it. Never raises.

    Confirmation: the requester said no → ``cancelled``. Approval: someone
    who could have approved it (full Guard, ``approvers`` rule) said no →
    ``denied``; the requester may also withdraw their own request.
    """
    try:
        row, refusal = await load_pending(ctx.bot, run_id, kind, getattr(ctx.guild, "id", None))
        if refusal is not None:
            return Resolution(refusal, row, closed=refusal.reason_code == "already_handled")
        requester = row.get("requested_by") or row.get("actor_id")
        clicker = ctx.actor.id
        if kind == CONFIRMATION:
            if clicker != requester:
                return Resolution(ActionResult.refused("not_requester"), row)
            status = "cancelled"
        elif clicker == requester:
            status = "cancelled"
        else:
            spec = registry.get(row["action_id"])
            if spec is None:
                return Resolution(ActionResult.refused("unknown_action"), row)
            ctx = _resumed_ctx(ctx, row, kind)
            try:
                params = spec.params.model_validate(row.get("params") or {})
            except ValidationError:
                params = None
            await warm_targets(spec, ctx, params)
            refusal = (guard.check_static(spec, ctx) if params is None
                       else guard.check(spec, ctx, params))
            if refusal is not None or not policy.approver_allowed(ctx.actor.member, ctx):
                return Resolution(refusal or ActionResult.refused("approver_role"), row)
            status = "denied"
        if _expired(row):
            status = "expired"
        claimed = await _claim(ctx.bot, row["id"], PENDING_STATUS[kind])
        if claimed is None:
            return Resolution(ActionResult.refused("already_handled"), row, closed=True)
        await _finish(ctx.bot, row["id"], status, refusal_reason=status,
                      approved_by=clicker if status == "denied" else None)
        result = ActionResult.refused(
            "request_expired" if status == "expired" else f"request_{status}")
        result.action_id = row["action_id"]
        result.run_id = row["id"]
        if status == "denied":
            _log_denied(ctx, row, clicker)
        return Resolution(result, row, closed=True)
    except Exception:  # noqa: BLE001
        logger.exception("decline of action run %s crashed", run_id)
        return Resolution(ActionResult.failed("internal"))


async def _claim(bot, run_id: int, from_status: str):
    repo = _repo(bot)
    try:
        return await asyncio.wait_for(repo.claim_run(run_id, from_status), timeout=DB_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - unsure = not ours
        logger.warning("could not claim action run %s: %s", run_id, exc)
        return None


async def _claim_and_close(bot, row, kind: str, status: str, reason: str) -> None:
    if await _claim(bot, row["id"], PENDING_STATUS[kind]) is not None:
        await _finish(bot, row["id"], status, refusal_reason=reason)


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
           params, result: ActionResult, verdict: Optional[judge.JudgeVerdict] = None) -> None:
    repo = _repo(ctx.bot)
    stored_params = (_clean(params.model_dump(mode="json")) if params is not None
                     else _clean(raw_params or {}))
    result_record = _clean({"done": result.done, "data": result.data})
    if spec is not None and spec.private_content:
        # Someone's own words (a reminder, a text to translate): kept out of
        # the audit, only their length remains (P2-02).
        stored_params, result_record = _redact(stored_params), _redact(result_record)
    if repo is not None:
        row = dict(
            action_id=action_id, guild_id=getattr(ctx.guild, "id", None),
            channel_id=getattr(ctx.channel, "id", None), actor_id=ctx.actor.id,
            surface=ctx.actor.surface, via_shade=ctx.via_shade, turn_id=ctx.turn_id,
            risk=result.risk, params=stored_params, status=result.status,
            refusal_reason=result.reason_code if result.status != "ok" else None,
            result=result_record,
            requested_by=ctx.requested_by or ctx.actor.id,
            judge_verdict=("error" if verdict and verdict.error
                           else verdict.decision if verdict else None),
            judge_reason=verdict.reason if verdict else None)
        if result.snapshot is not None:
            # Kept whole: an undo needs the exact previous value (P2-03).
            row["snapshot"] = result.snapshot
        if ctx.undo_of is not None:
            row["undo_of"] = int(ctx.undo_of)
    logged = (result.ok and spec is not None and spec.writes and ctx.via_shade
              and ctx.guild is not None)

    async def _write():
        run_id = None
        if repo is not None:
            try:
                run_id = await repo.insert_run(**row)
            except Exception as exc:  # noqa: BLE001
                logger.warning("action_runs write failed (%s): %s", action_id, exc)
        if logged:
            # After the row: the log's undo button carries its id (P2-04).
            from serverlogs.listeners.shades import log_action_run

            await log_action_run(ctx.bot, ctx.guild, action_id=action_id,
                                 shade=ctx.via_shade, requester_id=ctx.actor.id,
                                 channel_id=getattr(ctx.channel, "id", None),
                                 done=result.done, run_id=run_id,
                                 undoable=bool(spec.undo) and run_id is not None)

    if repo is not None or logged:
        _spawn(ctx.bot, _write(), f"action-run-{action_id}")


def _log_resolution(ctx: ActionContext, spec: ActionSpec, row, kind: str,
                    result: ActionResult) -> None:
    if not result.ok or ctx.guild is None:
        return
    from serverlogs.listeners import shades as logs

    requester = row.get("requested_by") or row.get("actor_id")
    undo = {"run_id": row.get("id"), "undoable": bool(spec.undo)}
    if kind == APPROVAL:
        coro = logs.log_approval_event(
            ctx.bot, ctx.guild, event="approval_granted", action_id=spec.id,
            shade=ctx.via_shade or "moddy", requester_id=requester, approver_id=ctx.actor.id,
            channel_id=row.get("channel_id"), done=result.done, **undo)
    else:
        coro = logs.log_approval_event(
            ctx.bot, ctx.guild, event="action_confirmed", action_id=spec.id,
            shade=ctx.via_shade or "moddy", requester_id=requester,
            channel_id=row.get("channel_id"), done=result.done, **undo)
    _spawn(ctx.bot, coro, f"action-log-{spec.id}")


def _log_denied(ctx: ActionContext, row, approver_id: Optional[int]) -> None:
    if ctx.guild is None:
        return
    from serverlogs.listeners import shades as logs

    _spawn(ctx.bot, logs.log_approval_event(
        ctx.bot, ctx.guild, event="approval_denied", action_id=row["action_id"],
        shade=row.get("via_shade") or "moddy",
        requester_id=row.get("requested_by") or row.get("actor_id"), approver_id=approver_id,
        channel_id=row.get("channel_id")), f"action-log-{row['action_id']}")


__all__ = ["run", "resume", "decline", "describe", "params_hash", "audit_reason",
           "PendingRequest", "Resolution", "CONFIRMATION", "APPROVAL", "Actor"]
