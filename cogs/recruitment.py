"""Recruitment — ``/recruitment``, the automatic closing and the retention purge.

``/recruitment`` opens the module's configuration for the administrator roles
the server chose: Discord hides ``/config`` from members without Manage Server.
It is visible to everyone and refuses whoever is not an administrator.

See docs/features/RECRUITMENT.md.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.recruitment import rules
from modules.configs.recruitment_config import RecruitmentConfigView
from services.recruitment_service import get_service
from utils.i18n import i18n
from utils.recruitment_views import error_card

HELP_CATEGORY = "server"

logger = logging.getLogger("moddy.cogs.recruitment")


class Recruitment(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.purge.start()
        self.closing.start()

    async def cog_unload(self):
        self.purge.cancel()
        self.closing.cancel()

    @app_commands.command(name="recruitment",
                          description="Manage the server's staff recruitment")
    @app_commands.guild_only()
    async def recruitment(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        locale = i18n.get_user_locale(interaction)
        if not self.bot.db or getattr(self.bot, "module_manager", None) is None:
            await interaction.followup.send(view=error_card("unavailable", locale),
                                            ephemeral=True)
            return
        stored = await self.bot.module_manager.get_module_config(
            interaction.guild_id, "recruitment", raise_errors=True) or {}
        perms = getattr(interaction.user, "guild_permissions", None)
        manage = bool(perms and perms.manage_guild)
        if not rules.is_admin(rules.normalize_config(stored), manage_guild=manage,
                              role_ids=[r.id for r in getattr(interaction.user, "roles", [])]):
            await interaction.followup.send(view=error_card("not_admin", locale),
                                            ephemeral=True)
            return
        await interaction.followup.send(
            view=RecruitmentConfigView(self.bot, interaction.guild_id, interaction.user.id,
                                       locale, stored, manage_guild=manage),
            ephemeral=True)

    @tasks.loop(hours=6)
    async def purge(self):
        try:
            expired = await get_service(self.bot).expire_pending()
            if expired:
                logger.info("Closed %s unanswered application(s)", expired)
        except Exception as exc:
            logger.warning("Recruitment expiry failed: %s", exc)
        try:
            removed = await get_service(self.bot).purge()
            if removed:
                logger.info("Removed %s expired application(s)", removed)
        except Exception as exc:  # a raised exception would stop the loop for good
            logger.warning("Recruitment purge failed: %s", exc)

    @tasks.loop(minutes=5)
    async def closing(self):
        try:
            await get_service(self.bot).close_due()
        except Exception as exc:
            logger.warning("Recruitment closing failed: %s", exc)

    @closing.before_loop
    @purge.before_loop
    async def before_purge(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Recruitment(bot))
