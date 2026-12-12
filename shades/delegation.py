"""Confirmations and approval requests of a shade's actions (PLAN §7.4, §7.7, P2-01).

The runner (``actions/runner.py``) decides **that** a request is needed and
stores it in ``action_runs``; this module is the shade side:

- :func:`make_poster` → the ``ActionContext.on_pending`` of a turn: posts the
  confirmation card or the approval request under the requester's message
  (``utils/shades_views.py``), in the current channel; an approval request
  goes to the shade's staff channel when the server set one and
  confidentiality allows it (:func:`_destination`, P2-10).
- an approval request is also answered by **replying** to it in plain words:
  :func:`is_request_message` (one Redis ``GET``, only for a reply to the bot)
  and :func:`on_reply`. The reply goes to the isolated judge with the request
  summary and nothing else (``actions.judge.judge_approval``): a "yes" in
  another conversation never reaches it, because only a reply **to this
  card** is looked at, and the judge decides whether that reply approves
  **this** request. Whoever replies passes the full Guard as if they had
  asked (``actions.runner.resume``).

Redis: ``shades:approval:<card message id>`` → run id, expiring with the
request (``policy.APPROVAL_TTL_S``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import discord

logger = logging.getLogger("moddy.shades.delegation")

REDIS_TIMEOUT_S = 1.0


def approval_key(message_id: int) -> str:
    return f"shades:approval:{message_id}"


async def _redis(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT_S)


def _destination(ctx, kind: Optional[str] = None) -> Any:
    """Where a request is posted. An **approval request** goes to the shade's staff
    channel when the server set one and every reader of it can read the current
    channel (PLAN §4.5, §8.8, P2-10); a confirmation (the requester's own click)
    and everything else stay in the current channel. ``shades.staff_channel`` is
    imported only then."""
    from actions.runner import APPROVAL

    if kind != APPROVAL:
        return ctx.channel
    try:
        from modules.shades import cached_settings
        cfg = cached_settings(ctx.bot, getattr(ctx.guild, "id", None))
        if cfg is None or not (getattr(cfg, "model_extra", None) or {}).get("staff_channel"):
            return ctx.channel
        from shades import staff_channel
        return staff_channel.destination(ctx.bot, ctx)
    except Exception:  # noqa: BLE001 - the current channel is always a valid place
        logger.debug("staff channel destination failed", exc_info=True)
        return ctx.channel


def make_poster(bot, *, locale: str, request_message_id: Optional[int]):
    """``ActionContext.on_pending`` for one shade turn."""

    async def post(request) -> bool:
        from actions.runner import APPROVAL
        from serverlogs.listeners.shades import log_approval_event
        from utils import shades_views

        ctx = request.ctx
        channel = _destination(ctx, request.kind)
        if channel is None:
            return False
        if request.kind == APPROVAL:
            view = shades_views.approval_view(
                ctx.guild, run_id=request.run_id, action_id=request.spec.id,
                params=request.params, requester_id=ctx.actor.id, missing=request.missing,
                expires_at=request.expires_at, locale=locale)
        else:
            view = shades_views.confirmation_view(
                ctx.guild, run_id=request.run_id, action_id=request.spec.id,
                params=request.params, requester_id=ctx.actor.id,
                expires_at=request.expires_at, reasons=request.reasons, locale=locale)
        reference = None
        if request_message_id and getattr(channel, "id", None) == getattr(ctx.channel, "id", None):
            reference = channel.get_partial_message(request_message_id)
        try:
            message = await channel.send(view=view, reference=reference, mention_author=False,
                                         allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("could not post a %s card: %s", request.kind, exc)
            return False
        if request.kind == APPROVAL:
            message_id = getattr(message, "id", None)
            if message_id:
                await _remember(bot, message_id, request.run_id)
                repo = getattr(getattr(bot, "db", None), "actions", None)
                if repo is not None:
                    try:
                        await repo.set_approval_message(request.run_id, message_id)
                    except Exception as exc:  # noqa: BLE001 - the buttons still work
                        logger.warning("could not store the approval message: %s", exc)
            spawn = getattr(bot, "spawn", None)
            coro = log_approval_event(bot, ctx.guild, event="approval_requested",
                                      action_id=request.spec.id, shade=ctx.via_shade or "moddy",
                                      requester_id=ctx.actor.id,
                                      channel_id=getattr(channel, "id", None),
                                      missing=request.missing)
            if spawn is not None:
                spawn(coro, name=f"shades-approval-log-{request.run_id}")
            else:
                coro.close()
        return True

    return post


async def _remember(bot, message_id: int, run_id: int) -> None:
    from actions import policy

    redis = getattr(bot, "redis", None)
    if redis is None:
        return
    try:
        await _redis(redis.set(approval_key(message_id), str(run_id), ex=policy.APPROVAL_TTL_S))
    except Exception as exc:  # noqa: BLE001 - the buttons still work
        logger.warning("could not remember an approval request: %s", exc)


async def request_of(redis, message_id: Optional[int]) -> Optional[int]:
    """The run id of the approval card ``message_id``, or None."""
    if redis is None or not message_id:
        return None
    try:
        value = await _redis(redis.get(approval_key(message_id)))
    except Exception:  # noqa: BLE001 - unknown = not a request
        return None
    if isinstance(value, bytes):
        value = value.decode()
    return int(value) if value and str(value).isdigit() else None


async def is_request_message(redis, message_id: Optional[int]) -> bool:
    return await request_of(redis, message_id) is not None


def summary_of(row: dict) -> dict:
    """What the approval judge reads about the request (no names, no context)."""
    from utils.shades_views import action_label

    return {"action": row.get("action_id"),
            "description": action_label(row.get("action_id", ""), "en-US"),
            "parameters": row.get("params") or {},
            "requested_by": str(row.get("requested_by") or row.get("actor_id"))}


async def on_reply(bot, guild, channel, perceived) -> bool:
    """A reply to an approval card. True = handled (no shade turn for it). Never raises."""
    try:
        return await _on_reply(bot, guild, channel, perceived)
    except Exception:  # noqa: BLE001
        logger.exception("approval reply failed")
        return False


async def _on_reply(bot, guild, channel, perceived) -> bool:
    from actions import judge, runner
    from actions.spec import ActionContext, Actor

    run_id = await request_of(getattr(bot, "redis", None), perceived.reply_to_id)
    if run_id is None:
        return False
    repo = getattr(getattr(bot, "db", None), "actions", None)
    row = await repo.get_run(run_id) if repo is not None else None
    if not row or row.get("guild_id") != guild.id or row.get("status") != "pending_approval":
        return False
    requester = row.get("requested_by") or row.get("actor_id")
    if perceived.author_id == requester:
        return False  # no self-approval: the requester's reply is a normal message
    verdict = await judge.judge_approval(bot, summary_of(row), perceived.content,
                                         guild_id=guild.id, approver_id=perceived.author_id,
                                         correlation_id=row.get("turn_id"))
    if verdict.error or verdict.decision == judge.CONFIRM:
        return False  # neither a clear yes nor a clear no: an ordinary message
    member = guild.get_member(perceived.author_id)
    if member is None:
        return False
    ctx = ActionContext(bot=bot, guild=guild, channel=channel,
                        actor=Actor(surface="shade", member=member, user_id=member.id))
    if verdict.decision == judge.ALLOW:
        resolution = await runner.resume(run_id, ctx, kind=runner.APPROVAL)
    else:
        resolution = await runner.decline(run_id, ctx, kind=runner.APPROVAL)
    await _after_reply(bot, guild, channel, row, resolution, perceived)
    return True


async def _after_reply(bot, guild, channel, row, resolution, perceived) -> None:
    """Refresh the card when the request closed; otherwise say why, quietly."""
    from utils import shades_views
    from utils.components_v2 import create_error_message
    from utils.i18n import t

    locale = shades_views._card_locale(bot, guild)
    result = resolution.result
    if resolution.closed:
        closed = dict(resolution.row or row)
        closed["status"] = shades_views._final_status(resolution)
        message_id = row.get("approval_message_id") or perceived.reply_to_id
        try:
            await channel.get_partial_message(message_id).edit(view=shades_views.resolved_view(
                guild, closed, locale, by=perceived.author_id, result=result))
        except discord.HTTPException:
            logger.debug("could not refresh approval card %s", message_id)
    if result.status in ("refused", "failed") and result.reason_code not in (
            "request_cancelled", "request_denied"):
        text = t(result.reason or "actions.reasons.internal", locale=locale,
                 **shades_views._flat(result.reason_vars))
        try:
            await channel.send(
                view=create_error_message(shades_views._tv("error_title", locale), text),
                reference=channel.get_partial_message(perceived.message_id),
                mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.debug("could not answer an approval reply")
