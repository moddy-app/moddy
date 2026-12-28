"""``/counting`` and the message listeners of the counting game.

The command is published only in servers where the Counting module is active.
"""

from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from actions.adapters.slash import result_view, run_interaction
from modules.counting import MODULE_ID
from moddy.app_commands import surfaces
from utils.counting_views import board_view
from utils.i18n import i18n

logger = logging.getLogger("moddy.cogs.counting")

HELP_CATEGORY = "community"


@app_commands.command(name="counting",
                      description="Show the counting leaderboard")
@surfaces(aliases=("topcount", "topinfini"))
@app_commands.guild_only()
async def counting_command(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "counting.show")
    if not result.ok:
        await interaction.followup.send(view=result_view(result, locale))
        return
    guild = interaction.guild
    await interaction.followup.send(view=board_view(
        locale, user_id=interaction.user.id, server=guild.name, now=int(time.time()),
        icon_url=guild.icon.url if guild.icon else None, **result.native),
                                    allowed_mentions=discord.AllowedMentions.none())


class Counting(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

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



async def setup(bot):
    await bot.add_cog(Counting(bot))
    bot.register_module_commands(MODULE_ID, [counting_command])
