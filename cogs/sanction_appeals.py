"""Sanction Appeals — the "you may appeal again" reminders.

Everything else of the module is driven by clicks; this loop only sends the
one reminder due 30 days after a refusal and forgets forms never sent.
See docs/features/SANCTION_APPEALS.md.
"""

from __future__ import annotations

import logging

from discord.ext import commands, tasks

from services.sanction_appeal_service import get_service

logger = logging.getLogger("moddy.cogs.sanction_appeals")


class SanctionAppeals(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.reminders.start()

    async def cog_unload(self):
        self.reminders.cancel()

    @tasks.loop(minutes=30)
    async def reminders(self):
        try:
            if not self.bot.db:
                return
            sent = await get_service(self.bot).send_due_reminders()
            if sent:
                logger.info("Sent %s appeal reminder(s)", sent)
            await self.bot.db.purge_appeal_drafts()
        except Exception as exc:  # a raised exception would stop the loop for good
            logger.warning("Appeal reminders failed: %s", exc)

    @reminders.before_loop
    async def before_reminders(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(SanctionAppeals(bot))
