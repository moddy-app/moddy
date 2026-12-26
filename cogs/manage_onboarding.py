"""What follows a move from Manage: the service, its events and its loops.

With ``MANAGE_MIGRATION_ENABLED`` off, ``bot.manage_onboarding`` exists but
sends and counts nothing. See services/manage_onboarding_service.py.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands, tasks

from services.manage_onboarding_service import ManageOnboardingService

logger = logging.getLogger("moddy.cogs.manage_onboarding")


class ManageOnboarding(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.service = bot.manage_onboarding = ManageOnboardingService(bot)

    async def cog_load(self):
        self.arrivals.start()
        self.recaps.start()

    async def cog_unload(self):
        self.arrivals.cancel()
        self.recaps.cancel()

    @tasks.loop(minutes=5)
    async def arrivals(self):
        try:
            await self.service.send_queued()
        except Exception:  # noqa: BLE001 - a raised exception would stop the loop
            logger.exception("Queued arrival messages not sent")

    @tasks.loop(hours=1)
    async def recaps(self):
        try:
            await self.service.send_recaps()
        except Exception:  # noqa: BLE001
            logger.exception("Recaps not sent")

    @arrivals.before_loop
    async def before_arrivals(self):
        await self.bot.wait_until_ready()

    @recaps.before_loop
    async def before_recaps(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        try:
            await self.service.on_member_join(member)
        except Exception as exc:  # noqa: BLE001 - a proposal is never worth an error
            logger.warning("Proposal check (join) failed in %s: %s", member.guild.id, exc)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        try:
            await self.service.on_message(message)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Proposal check (message) failed: %s", exc)


async def setup(bot):
    await bot.add_cog(ManageOnboarding(bot))
