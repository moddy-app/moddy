"""``/help``, ``!help``, ``!aide``: the commands a member can use here."""

from __future__ import annotations

from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands

from actions.adapters.text import catalogue
from moddy.app_commands import surfaces
from utils.errors import NotFound
from utils.help_views import HelpContext, HelpListView, build_command_card, build_group_card
from utils.incognito import add_incognito_option, get_incognito_setting

HELP_CATEGORY = "general"


class Help(commands.Cog):
    """The command list, generated from the commands themselves."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="See the commands you can use and how to use them")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        command="Show the details of this command",
        incognito="Make response visible only to you",
    )
    @surfaces(aliases=("commands", "commandes", "aide", "modhelp"))
    @add_incognito_option()
    async def help_command(self, interaction: discord.Interaction,
                           command: Optional[app_commands.Range[str, 1, 100]] = None,
                           incognito: Optional[bool] = None):
        private = get_incognito_setting(interaction)
        await interaction.response.defer(ephemeral=private)
        context = await HelpContext.from_interaction(interaction, public=not private)
        view = await self._details(context, command) if command else HelpListView(context)
        await interaction.followup.send(view=view, ephemeral=private)

    async def _details(self, context: HelpContext, typed: str) -> discord.ui.LayoutView:
        """The card of the command or group ``typed`` names."""
        name = typed.strip().removeprefix(context.prefix).lstrip("/").lower()
        by_name = {e.name: e for e in catalogue.entries(self.bot)}  # slash-only ones too
        entry = by_name.get(name)
        if entry is None:
            match = catalogue.resolve(self.bot, name.split(), context.locale)
            if match is not None and match.entry is None:
                usable = [e for e in context.entries if e.root is match.group]
                if usable:
                    return build_group_card(context, match.group.qualified_name, usable)
            elif match is not None:
                entry = match.entry
        if entry is None or not await context.exists(entry):
            raise NotFound(key="command_not_found", command=f"`{typed[:80].replace('`', chr(39))}`",
                           help=f"`{context.prefix}help`")
        return build_command_card(context, entry)

    @help_command.autocomplete("command")
    async def _complete(self, interaction: discord.Interaction,
                        current: str) -> List[app_commands.Choice[str]]:
        context = await HelpContext.from_interaction(interaction, public=False)
        wanted = current.strip().lstrip("/").lower()
        return [app_commands.Choice(name=e.name, value=e.name)
                for e in sorted(context.entries, key=lambda e: (not e.name.startswith(wanted), e.name))
                if wanted in e.name or wanted in e.localized_name(context.locale)][:25]


async def setup(bot):
    await bot.add_cog(Help(bot))
