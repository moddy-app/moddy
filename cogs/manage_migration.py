"""Transfer from Manage: the service and its loops (services/manage_migration_service.py).

With ``MANAGE_MIGRATION_ENABLED`` off, ``bot.manage_migration`` exists but is
disabled: no loop, no route, no screen. See docs/features/MANAGE_MIGRATION.md.
"""

from __future__ import annotations

import logging

from discord.ext import commands, tasks

from services.manage_migration_service import ManageMigrationService

logger = logging.getLogger("moddy.cogs.manage_migration")


class ManageMigration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.service = ManageMigrationService(bot)
        bot.manage_migration = self.service
        if self.service.enabled:
            self.watch.start()
            self.hourly.start()

    async def cog_unload(self):
        self.watch.cancel()
        self.hourly.cancel()
        await self.service.client.close()

    async def _step(self, name: str, work) -> None:
        """One step failing never stops the loop nor the next step."""
        try:
            await work()
        except Exception as exc:  # noqa: BLE001
            logger.error("Manage transfer: %s failed", name, exc_info=exc)

    @tasks.loop(minutes=1)
    async def watch(self):
        if self.bot.db is None:
            return
        await self._step("resume", self.service.resume_stale)
        await self._step("push", self.service.push_unsynced)

    @tasks.loop(hours=1)
    async def hourly(self):
        # The first turn is the startup pass of the modules left for later.
        if self.bot.db is None:
            return
        await self._step("retry", self.service.retry_unreachable)
        await self._step("later", self.service.run_later)
        await self._step("presence", self.service.refresh_presence)

    @watch.before_loop
    @hourly.before_loop
    async def before_loops(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        if self.service.enabled and self.bot.db is not None:
            await self._step("removal", lambda: self.service.guild_removed(guild.id))


async def setup(bot):
    await bot.add_cog(ManageMigration(bot))
