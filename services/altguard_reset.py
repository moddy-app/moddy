"""Send someone back behind every AltGuard gate they passed.

Erasing one's AltGuard data (``/privacy``) also erases what would link a second
account to them: keeping the access it gave would make evasion too easy. So the
person must verify again on every server where the service had let them in.

Only a pass given **by the service** is taken back: a refusal stays a refusal,
and a member let in by hand stays in, it is a moderator's decision.

Moddy and the AltGuard mini-bot each handle the servers whose gate they run.
What is left to do is read from the database (an erasure must be pending), so
the unsigned Redis message can never take a verification away by itself.
"""

from __future__ import annotations

import asyncio
import logging

import discord

from db.repositories.altguard import STATUS_PENDING
from minibots import status as mstatus
from modules.module_manager import app_of

logger = logging.getLogger("moddy.altguard.reset")

#: How long the mini-bots get before the erasure is retried later.
MINIBOT_WAIT_S = 10
CONCURRENCY = 5


async def reset_gates(bot, user_id: int) -> None:
    """Close the gates this app runs. Raises if one could not be closed."""
    app = app_of(bot)
    slots = asyncio.Semaphore(CONCURRENCY)

    async def _one(guild_id: int) -> None:
        async with slots:
            guild = bot.get_guild(guild_id)
            if guild is not None and guild.unavailable:
                raise RuntimeError(f"guild {guild_id} is unavailable")
            module = await bot.module_manager.get_module_instance(guild_id, "altguard") \
                if guild is not None else None
            if module is not None and module.enabled:
                await module.reset_member(user_id)
            else:  # nobody runs that gate: only what a later join would read
                await bot.db.set_altguard_member_status(guild_id, user_id, STATUS_PENDING)

    guilds = [g for g, owner in await bot.db.altguard_gates_to_reset(user_id) if owner == app]
    errors = [e for e in await asyncio.gather(*(_one(g) for g in guilds), return_exceptions=True)
              if isinstance(e, BaseException)]
    if errors:
        raise errors[0]


async def reset_everywhere(bot, user_id: int) -> None:
    """From Moddy: its own gates, then ask the mini-bots for theirs and wait."""
    await reset_gates(bot, user_id)
    if not await bot.db.altguard_gates_to_reset(user_id):
        return
    if bot.redis is None:
        raise RuntimeError("no Redis: the AltGuard bot cannot be reached")
    await bot.redis.publish(mstatus.CONTROL_CHANNEL, mstatus.control_message(
        mstatus.CTRL_ALTGUARD_RESET, user_id=str(user_id)))
    for _ in range(MINIBOT_WAIT_S):
        await asyncio.sleep(1)
        if not await bot.db.altguard_gates_to_reset(user_id):
            return
    raise RuntimeError("the AltGuard bot did not close all its gates")


async def find_member(guild: discord.Guild, user_id: int):
    """The member, None if they left. Any other Discord error is raised: taking
    it for a departure would leave the verified role in place."""
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return None
    return member
