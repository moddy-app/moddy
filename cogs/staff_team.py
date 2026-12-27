"""Staff team — ``/rank``, ``/derank``, ``/absence``, ``/staff`` and the absence loop.

The commands are published per server, only where the ``staff`` module is
active. Every answer is private. See docs/features/STAFF_TEAM.md.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.staff_service import get_service
from utils import staff_icons
from utils.background import spawn
from utils.i18n import i18n
from utils.staff_views import (
    absence_screen, member_screen, rank_view, team_screen,
)

logger = logging.getLogger("moddy.cogs.staff_team")

HELP_CATEGORY = "server"
MODULE_ID = "staff"


async def _answer(interaction: discord.Interaction, view) -> None:
    await interaction.followup.send(view=view, ephemeral=True,
                                    allowed_mentions=discord.AllowedMentions.none())


@app_commands.command(name="rank", description="Promote a staff member or give them a post")
@app_commands.describe(member="The member", role="The new rank")
@app_commands.guild_only()
async def rank_command(interaction: discord.Interaction, member: discord.Member,
                       role: Optional[discord.Role] = None):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await _answer(interaction, await rank_view(
        interaction, member.id, role.id if role else None))


@app_commands.command(name="derank",
                      description="Demote a staff member or remove them from a post")
@app_commands.describe(member="The member", role="The new rank")
@app_commands.guild_only()
async def derank_command(interaction: discord.Interaction, member: discord.Member,
                         role: Optional[discord.Role] = None):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await _answer(interaction, await rank_view(
        interaction, member.id, role.id if role else None))


@app_commands.command(name="absence", description="Declare, see or cancel your absences")
@app_commands.guild_only()
async def absence_command(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await _answer(interaction, await absence_screen(
        interaction.client, interaction.guild_id, interaction.user.id,
        i18n.get_user_locale(interaction)))


@app_commands.command(name="staff", description="See the staff team")
@app_commands.describe(member="The staff member to look at")
@app_commands.guild_only()
async def staff_command(interaction: discord.Interaction,
                        member: Optional[discord.Member] = None):
    await interaction.response.defer(ephemeral=True, thinking=True)
    locale = i18n.get_user_locale(interaction)
    if member is None:
        view = await team_screen(interaction.client, interaction.guild, locale)
    else:
        view = await member_screen(interaction.client, interaction.guild, interaction.user,
                                   member.id, locale)
    await _answer(interaction, view)


class StaffTeam(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.absences.start()
        # In the background: starting must not wait for an upload.
        spawn(staff_icons.load(self.bot), name="staff-icons")

    async def cog_unload(self):
        self.absences.cancel()

    @tasks.loop(minutes=1)
    async def absences(self):
        try:
            if self.bot.db:
                await get_service(self.bot).sweep()
        except Exception as exc:  # a raised exception would stop the loop for good
            logger.warning("Absence sweep failed: %s", exc)

    @absences.before_loop
    async def before_absences(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(StaffTeam(bot))
    bot.register_module_commands(
        MODULE_ID, [rank_command, derank_command, absence_command, staff_command])
