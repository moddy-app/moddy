"""``/counting``, the message listeners of the counting game and the weekly role.

The command is published only in servers where the Counting module is active.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import result_view, run_interaction
from core.counting import rules as core
from modules.counting import MODULE_ID
from moddy.app_commands import surfaces
from utils import counting_icons
from utils.background import spawn
from utils.counting_views import load_board, member_view
from utils.i18n import i18n

logger = logging.getLogger("moddy.cogs.counting")

HELP_CATEGORY = "community"


@app_commands.command(name="counting",
                      description="Show the counting leaderboard")
@surfaces(aliases=("topcount", "topinfini"))
@app_commands.guild_only()
@app_commands.describe(member="Show one member's scores instead")
async def counting_command(interaction: discord.Interaction,
                           member: Optional[discord.Member] = None):
    await interaction.response.defer(thinking=True)
    no_ping = discord.AllowedMentions.none()
    if member is None:
        _, view = await load_board(interaction)
        await interaction.followup.send(view=view, allowed_mentions=no_ping)
        return
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "counting.show", member_id=member.id)
    if not result.ok:
        await interaction.followup.send(view=result_view(result, locale))
        return
    board = result.native
    await interaction.followup.send(view=member_view(
        locale, member_id=member.id, member=board["member"], week=board["week_member"],
        milestone=board["milestone"],
        avatar_url=member.display_avatar.url), allowed_mentions=no_ping)


class Counting(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        spawn(counting_icons.load(self.bot), name="counting-icons")
        self.weekly.start()

    async def cog_unload(self):
        self.weekly.cancel()

    async def _module(self, guild_id):
        manager = self.bot.module_manager
        if not guild_id or manager is None or self.bot.db is None:
            return None
        module = await manager.get_module_instance(guild_id, MODULE_ID)
        return module if module is not None and module.enabled else None

    async def _run(self, guild_id, method: str, *args) -> None:
        """A broken server costs that server only."""
        try:
            module = await self._module(guild_id)
            if module is not None:
                await getattr(module, method)(*args)
        except Exception:  # noqa: BLE001
            logger.error("Counting %s failed in %s", method, guild_id, exc_info=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is not None and not message.author.bot:
            await self._run(message.guild.id, "on_message", message)

    @tasks.loop(minutes=10)
    async def weekly(self):
        if self.bot.db is None:
            return
        try:
            for guild_id in await self.bot.db.counting.playing_guilds():
                await self._run(guild_id, "award_week")
            await self.bot.db.counting.purge_weeks(
                core.week_start() - timedelta(weeks=core.KEEP_WEEKS))
        except Exception:  # noqa: BLE001 - the loop must survive
            logger.warning("Counting weekly pass failed", exc_info=True)

    @weekly.before_loop
    async def before_weekly(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Counting(bot))
    bot.register_module_commands(MODULE_ID, [counting_command])
