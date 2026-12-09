"""Shades conversation entry points (PLAN §4.6, §5.2, §14.2).

``cogs/shades.py`` spawns:

- :func:`on_wake` for a message that calls the shade (P1-03 wake signal);
- :func:`on_message` for every other perceived message;
- :func:`on_reaction` for a reaction in a perceived channel.

P1-04 attaches each message to a conversation, takes the per-conversation
turn lock, waits the short batching window, gathers the messages that arrived
meanwhile, and **logs the decision** (debug). Nothing is answered yet: the
gate and the generation (P1-05) plug into :func:`run_turn`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from shades import conversations as conv
from shades.builtin import MODDY

logger = logging.getLogger("moddy.shades.service")

Sleeper = Callable[[float], Awaitable[None]]


def _bot_id(bot) -> Optional[int]:
    return getattr(getattr(bot, "user", None), "id", None)


async def on_wake(bot, perceived, signal, *, now: Optional[float] = None,
                  sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """The shade was called by ``perceived`` (``signal``: ``shades.wake.WakeSignal``)."""
    attachment = await conv.attach(getattr(bot, "redis", None), perceived, signal,
                                   now=now, bot_user_id=_bot_id(bot), names=MODDY.wake_names())
    return await run_turn(bot, perceived, attachment, signal=signal, sleep=sleep)


async def on_message(bot, perceived, *, now: Optional[float] = None,
                     sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """A perceived message that did not call the shade."""
    attachment = await conv.attach(getattr(bot, "redis", None), perceived, None,
                                   now=now, bot_user_id=_bot_id(bot), names=MODDY.wake_names())
    if attachment.conversation_id is None:
        return None
    if attachment.addressed == "no":
        # Part of the conversation, not for the shade. If a turn is running it
        # joins the next one as context.
        await _note_pending(bot, perceived, attachment)
        return None
    return await run_turn(bot, perceived, attachment, signal=None, sleep=sleep)


async def on_reaction(bot, *, channel_id: int, message_id: int, user_id: int) -> bool:
    return await conv.on_reaction(getattr(bot, "redis", None), channel_id=channel_id,
                                  message_id=message_id, user_id=user_id)


async def _note_pending(bot, perceived, attachment) -> None:
    redis = getattr(bot, "redis", None)
    if redis is None:
        return
    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    try:
        if await redis.exists(conv.lock_key(key)):
            await conv.add_pending(redis, key, perceived.message_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("pending note failed: %s", exc)


async def run_turn(bot, perceived, attachment, *, signal=None,
                   sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """One turn at a time per conversation; messages during a turn join the next.

    Returns the logged decision (tests), or None when another turn holds the
    lock (the message was added to its pending list).
    """
    redis = getattr(bot, "redis", None)
    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    if redis is None:
        decision = _decision(perceived, attachment, signal, [], busy=False)
        logger.debug("shades turn (no redis): %s", decision)
        return decision
    async with conv.turn(redis, key) as held:
        if not held:
            try:
                await conv.add_pending(redis, key, perceived.message_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug("add_pending failed: %s", exc)
            return None
        settings = conv.default_settings()
        if settings.batch_window_s > 0:
            await sleep(settings.batch_window_s)  # answer once to back-to-back messages
        try:
            pending = await conv.take_pending(redis, key)
        except Exception:  # noqa: BLE001
            pending = []
        busy = await conv.busy_state(redis, perceived.channel_id)
        decision = _decision(perceived, attachment, signal, pending, busy=busy.busy)
        # P1-05: gate for "maybe", then build_context + generation + send,
        # then conv.start_or_resume / conv.record_shade_message.
        logger.debug("shades turn: %s", decision)
        return decision


def _decision(perceived, attachment, signal, pending, *, busy: bool) -> dict:
    return {
        "guild_id": perceived.guild_id, "channel_id": perceived.channel_id,
        "message_id": perceived.message_id, "author_id": perceived.author_id,
        "conversation_id": attachment.conversation_id, "addressed": attachment.addressed,
        "reason": attachment.reason, "wake": getattr(signal, "kind", None),
        "strength": getattr(signal, "strength", None), "pending": pending, "busy": busy,
        "at": time.time(),
    }
