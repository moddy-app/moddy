"""``automod.review_message``: a shade submits a message, the automod judges it (P2-05).

PLAN §7.6, RL-03. The shade decides nothing. This handler only checks that
the message may be reviewed, counts the report and hands **the message
alone** to ``AutomodModule.review_reported`` in the background. What reaches
the automod's decision model is what reaches it for any message: the
message, its context in its own channel, the server's rules. Never the
reporter, their words, the conversation, the number of reports or the
shade's opinion — none of them is even a parameter of the review.

Rules held here, in code:

- **Ten reports = one review**: the first report of a message in
  :data:`DEDUP_TTL_S` starts the review; the next ones only join it
  (``shades:report:msg:<guild>:<message>``).
- **Report limit**: :data:`REPORTS_PER_WINDOW` per member per
  :data:`REPORT_WINDOW_S` (duplicates included).
- **Abusive reports**: a report whose message the automod clears is
  *rejected*. :data:`REJECTED_LIMIT` rejected reports within
  :data:`REJECTED_WINDOW_S` and the member cannot report through a shade for
  :data:`SUSPENSION_S`.
- The answer the shade reads is the same whether the review starts or was
  already running, and never carries a verdict: a shade cannot tell, and
  so cannot announce, what the automod decided.
- Redis down = no report (fail-closed ``report_unavailable``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import discord
from pydantic import BaseModel, Field

from actions.spec import ActionContext, ActionResult

logger = logging.getLogger("moddy.actions.automod_review")

MODULE_ID = "automod_ai"

REPORTS_PER_WINDOW = 5
REPORT_WINDOW_S = 3600
REJECTED_LIMIT = 3
REJECTED_WINDOW_S = 7 * 24 * 3600
SUSPENSION_S = 24 * 3600
DEDUP_TTL_S = 24 * 3600
REVIEW_TIMEOUT_S = 90.0
REDIS_TIMEOUT_S = 1.0

PENDING = "pending"
CLEARED = "cleared"

#: What the model reads, whatever happens next (never a verdict).
SUBMITTED_NOTE = ("Submitted to the automod. It judges the message on its own, by the "
                  "server's rules; you do not know and do not announce its decision.")


class ReviewParams(BaseModel):
    model_config = {"extra": "forbid"}

    message_id: int = Field(..., description="Id of the message to submit")
    channel_id: Optional[int] = Field(
        None, description="Channel of that message; omit for the current channel")


# --------------------------------------------------------------------------- #
# Redis keys
# --------------------------------------------------------------------------- #

def message_key(guild_id: int, message_id: int) -> str:
    return f"shades:report:msg:{guild_id}:{message_id}"


def reporters_key(guild_id: int, message_id: int) -> str:
    return f"shades:report:reporters:{guild_id}:{message_id}"


def rate_key(guild_id: int, user_id: int, window: int) -> str:
    return f"shades:report:rate:{guild_id}:{user_id}:{window}"


def rejected_key(guild_id: int, user_id: int) -> str:
    return f"shades:report:rejected:{guild_id}:{user_id}"


def suspended_key(guild_id: int, user_id: int) -> str:
    return f"shades:report:suspended:{guild_id}:{user_id}"


async def _r(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT_S)


def _text(value) -> Optional[str]:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


# --------------------------------------------------------------------------- #
# The action
# --------------------------------------------------------------------------- #

def _module(ctx: ActionContext):
    manager = getattr(ctx.bot, "module_manager", None)
    active = (getattr(manager, "active_modules", None) or {}).get(getattr(ctx.guild, "id", None))
    return (active or {}).get(MODULE_ID)


async def review_message(ctx: ActionContext, p: ReviewParams) -> ActionResult:
    module = _module(ctx)
    if module is None:
        return ActionResult.refused("review_unavailable")
    if not getattr(module, "shade_decisions", False):
        return ActionResult.refused("review_disabled")
    channel = ctx.guild.get_channel(int(p.channel_id)) if p.channel_id else ctx.channel
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    try:
        message = await channel.fetch_message(int(p.message_id))
    except discord.NotFound:
        return ActionResult.refused("report_message_missing")
    blocker = module.review_blocker(message)
    if blocker is not None:
        return ActionResult.refused(blocker)

    redis = getattr(ctx.bot, "redis", None)
    if redis is None:
        return ActionResult.refused("report_unavailable")
    guild_id, user_id = ctx.guild.id, ctx.actor.id
    try:
        if await _r(redis.exists(suspended_key(guild_id, user_id))):
            return ActionResult.refused("report_suspended", hours=SUSPENSION_S // 3600)
        window = int(time.time() // REPORT_WINDOW_S)
        key = rate_key(guild_id, user_id, window)
        count = int(await _r(redis.incr(key)))
        if count == 1:
            await _r(redis.expire(key, REPORT_WINDOW_S * 2))
        if count > REPORTS_PER_WINDOW:
            return ActionResult.refused("report_limit", max=REPORTS_PER_WINDOW)
        first = await _r(redis.set(message_key(guild_id, message.id), PENDING,
                                   ex=DEDUP_TTL_S, nx=True))
        await _r(redis.sadd(reporters_key(guild_id, message.id), str(user_id)))
        await _r(redis.expire(reporters_key(guild_id, message.id), DEDUP_TTL_S))
        state = None if first else _text(await _r(redis.get(message_key(guild_id, message.id))))
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.warning("report state unavailable in %s: %s", guild_id, exc)
        return ActionResult.refused("report_unavailable")

    if first:
        _spawn(ctx.bot, review(ctx.bot, module, message), name=f"automod-review-{message.id}")
    elif state == CLEARED:
        # The same message was already reviewed and cleared: this report is
        # rejected too (it changes nothing about the verdict).
        await reject(redis, guild_id, user_id)
    return ActionResult("ok", done={"message_id": message.id, "channel_id": channel.id,
                                    "review": "started" if first else "joined"},
                        data={"submitted": True, "note": SUBMITTED_NOTE})


def _spawn(bot, coro, *, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if callable(spawn):
        spawn(coro, name=name)
        return
    from utils.background import spawn as bg_spawn

    bg_spawn(coro, name=name)


# --------------------------------------------------------------------------- #
# The review (background)
# --------------------------------------------------------------------------- #

async def review(bot, module, message) -> str:
    """Run the isolated review, then settle the reports. Never raises."""
    redis = getattr(bot, "redis", None)
    guild_id = module.guild_id
    try:
        outcome = await asyncio.wait_for(module.review_reported(message),
                                         timeout=REVIEW_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - rule 13: costs this review only
        logger.warning("automod review of %s failed: %s", getattr(message, "id", None), exc)
        outcome = "error"
    if redis is None:
        return outcome
    try:
        key = message_key(guild_id, message.id)
        if outcome == "error":
            # Nothing was decided: a later report may try again.
            await _r(redis.delete(key))
            return outcome
        await _r(redis.set(key, outcome, ex=DEDUP_TTL_S))
        if outcome == CLEARED:
            for raw in await _r(redis.smembers(reporters_key(guild_id, message.id))) or ():
                try:
                    await reject(redis, guild_id, int(_text(raw)))
                except (TypeError, ValueError):
                    continue
    except Exception as exc:  # noqa: BLE001
        logger.warning("report bookkeeping failed in %s: %s", guild_id, exc)
    return outcome


async def reject(redis, guild_id: int, user_id: int) -> bool:
    """Count one rejected report; True when the member just lost the right to report."""
    try:
        key = rejected_key(guild_id, user_id)
        count = int(await _r(redis.incr(key)))
        if count == 1:
            await _r(redis.expire(key, REJECTED_WINDOW_S))
        if count >= REJECTED_LIMIT:
            await _r(redis.set(suspended_key(guild_id, user_id), "1", ex=SUSPENSION_S))
            await _r(redis.delete(key))
            return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("rejected report not counted in %s: %s", guild_id, exc)
    return False


__all__ = ["ReviewParams", "review_message", "review", "reject", "REPORTS_PER_WINDOW",
           "REPORT_WINDOW_S", "REJECTED_LIMIT", "REJECTED_WINDOW_S", "SUSPENSION_S",
           "DEDUP_TTL_S", "SUBMITTED_NOTE"]
