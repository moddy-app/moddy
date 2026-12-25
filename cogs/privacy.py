"""/privacy — exercise one's personal data rights (GDPR) from Discord.

A copy of everything, erasure, refusal of the message history, and a form to
the team for the rest. Global (servers, DMs, user install) and never blocked by
a suspension: a right does not depend on a sanction. Always ephemeral, whatever
the user's incognito preference.

See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from utils.i18n import i18n
from utils.privacy_views import PrivacyView, history_state


class Privacy(commands.Cog):
    """The /privacy command."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="privacy", description="Get, delete or limit your personal data")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def privacy(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            view=PrivacyView(i18n.get_user_locale(interaction),
                             history=history_state(self.bot, interaction.user.id)),
            ephemeral=True)


async def setup(bot):
    await bot.add_cog(Privacy(bot))
