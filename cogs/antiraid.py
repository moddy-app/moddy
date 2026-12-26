"""Lifts the anti-raid lockdowns whose time is up (services/antiraid_service.py).

The deadline is stored with the lockdown, so a restart in the middle of one
changes nothing: the first pass after boot lifts what is overdue.
"""

from __future__ import annotations

import logging

from discord.ext import commands, tasks

from services.antiraid_service import get_service

logger = logging.getLogger("moddy.cogs.antiraid")


class Antiraid(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.sweeper.start()

    def cog_unload(self):
        self.sweeper.cancel()

    @tasks.loop(seconds=30)
    async def sweeper(self):
        if not self.bot.db:
            return
        try:
            await get_service(self.bot).sweep()
        except Exception as e:  # noqa: BLE001 - a raised error stops the loop for good
            logger.warning("Anti-raid sweep failed: %s", e)

    @sweeper.before_loop
    async def before_sweeper(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Antiraid(bot))
