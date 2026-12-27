"""/privacy — download or delete one's personal data (GDPR) from Discord.

Global (servers, DMs, user install) and never blocked by a suspension: a right
does not depend on a sanction. Always ephemeral, whatever the user's incognito
preference. The loop finishes the erasures a service being down interrupted.

See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.privacy_actions import retry_erasures
from utils.i18n import i18n
from utils.privacy_views import PrivacyView

HELP_CATEGORY = "personal"

logger = logging.getLogger("moddy.cogs.privacy")


class Privacy(commands.Cog):
    """The /privacy command."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.finish_erasures.start()

    async def cog_unload(self):
        self.finish_erasures.cancel()

    @app_commands.command(name="privacy", description="Download or delete your personal data")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def privacy(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=PrivacyView(i18n.get_user_locale(interaction)), ephemeral=True)

    @tasks.loop(minutes=10)
    async def finish_erasures(self):
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            await retry_erasures(self.bot)
        except Exception as exc:  # noqa: BLE001 - the loop must survive a DB hiccup
            logger.error("Error finishing the pending erasures: %s", exc, exc_info=True)

    @finish_erasures.before_loop
    async def before_finish_erasures(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Privacy(bot))
