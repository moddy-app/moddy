"""``/slowmode``: the Discord side, and the hand-over with Adaptive Slowmode.

A manual slowmode on a channel the Adaptive Slowmode module watches would be
undone at the next change of activity. The choice made here: **the moderator
wins and the module pauses on that channel** (a *hold*), until the moderator
removes the slowmode with ``/slowmode 0`` (the module takes the channel back) or
somebody changes the value by hand (the hold is stale, the module takes it back).

The hold is set in memory BEFORE the edit (so the module cannot undo the new
value between the edit and the bookkeeping) and rolled back if Discord refuses;
it is stored in ``channel_slowmode_holds`` afterwards so a restart keeps it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import discord

logger = logging.getLogger("moddy.channel_slowmode")

MODULE_ID = "adaptive_slowmode"

#: ``SlowmodeOutcome.adaptive``
ADAPTIVE_NONE = "none"          # the module does not watch this channel
ADAPTIVE_PAUSED = "paused"      # watched: paused while the manual value stands
ADAPTIVE_RESUMED = "resumed"    # watched: the manual value is gone, the module is back


@dataclass
class SlowmodeOutcome:
    channel_id: int
    delay: int
    previous: int
    adaptive: str = ADAPTIVE_NONE

    @property
    def changed(self) -> bool:
        return self.delay != self.previous


async def _module(bot, guild_id: int):
    """The Adaptive Slowmode instance of the guild, or ``None``. Never raises."""
    try:
        manager = getattr(bot, "module_manager", None)
        if manager is None:
            return None
        return await manager.get_module_instance(guild_id, MODULE_ID)
    except Exception as exc:  # noqa: BLE001 - slowmode must work without the module
        logger.debug("Adaptive slowmode lookup failed (guild %s): %s", guild_id, exc)
        return None


async def set_slowmode(bot, channel, delay: int, moderator_id: int, *,
                       audit_reason: str) -> SlowmodeOutcome:
    """Set ``delay`` seconds (0 removes it). Discord refusals propagate, with the
    pause rolled back: a refused edit changes nothing."""
    guild_id = channel.guild.id
    previous = int(channel.slowmode_delay or 0)
    module = await _module(bot, guild_id)
    watched = bool(module is not None and module.watches(channel.id))
    was_held_value = module.held.get(channel.id) if module is not None else None

    # 1. the module steps aside before the value changes
    if watched and delay > 0:
        module.hold(channel.id, delay)

    # 2. the edit (skipped when the value is already right)
    try:
        if delay != previous:
            await channel.edit(slowmode_delay=delay, reason=audit_reason[:512])
    except (discord.Forbidden, discord.HTTPException):
        if watched and delay > 0:
            if was_held_value is None:
                module.held.pop(channel.id, None)
            else:
                module.hold(channel.id, was_held_value)
        raise

    # 3. bookkeeping
    adaptive = ADAPTIVE_NONE
    db = getattr(bot, "db", None)
    try:
        if delay > 0 and watched:
            adaptive = ADAPTIVE_PAUSED
            if db is not None:
                await db.set_slowmode_hold(channel.id, guild_id, delay=delay, set_by=moderator_id)
        else:
            # delay 0, or a channel the module does not watch: no hold to keep
            released = module.release(channel.id) if module is not None else False
            if delay == 0 and watched:
                adaptive = ADAPTIVE_RESUMED
            if (released or was_held_value is not None) and db is not None:
                await db.delete_slowmode_hold(channel.id)
    except Exception as exc:  # noqa: BLE001 - the slowmode itself is already applied
        logger.warning("Slowmode hold bookkeeping failed (channel %s): %s", channel.id, exc)

    return SlowmodeOutcome(channel_id=channel.id, delay=delay, previous=previous, adaptive=adaptive)
