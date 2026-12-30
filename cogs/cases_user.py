"""
Personal Cases command — ``/mycases``.

Lets a member browse their own moderation cases (subject = their Discord
account) across every server, with live filters and pagination, or jump
straight to a case via its public reference. Internal staff notes are never
shown. Read-only, ephemeral.
"""

import logging
from typing import Optional

import discord
from discord import app_commands, ui
from discord.ext import commands

from utils.i18n import t, get_locale
from utils.cases_views import CasesBrowserView
from moddy.app_commands import surfaces

HELP_CATEGORY = "personal"

logger = logging.getLogger('moddy.cases_user')


class CasesUserCog(commands.Cog):
    """User command to browse their own cases."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="mycases", description="Browse your moderation cases across all servers")
    @surfaces(private=True)
    @app_commands.describe(case="Optional: open a specific case directly by its reference (e.g. A7F2K9)")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def mycases_command(self, interaction: discord.Interaction, case: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        locale = get_locale(interaction)

        # Unexpected errors are intentionally NOT swallowed here: they propagate
        # to the centralized app-command error handler (see CLAUDE.md), which
        # logs them, files an error code and shows the standard error view.
        view = CasesBrowserView(
            self.bot,
            mode="user",
            viewer_id=interaction.user.id,
            locale=locale,
            subject_type="discord_user",
            subject_id=interaction.user.id,
        )

        # Optional: jump straight to a case by reference.
        if case:
            opened = await view.open_reference(case.strip())
            if not opened:
                await interaction.followup.send(view=_not_found(locale, case), ephemeral=True)
                return
            await interaction.followup.send(view=view, ephemeral=True)
            return

        await view.refresh()
        await interaction.followup.send(view=view, ephemeral=True)


def _not_found(locale: str, reference: str) -> ui.LayoutView:
    from utils.errors import build_error_card
    return build_error_card(
        t('commands.cases.browser.not_found_title', locale=locale),
        t('commands.cases.browser.not_found', locale=locale, id=f"`{reference[:100]}`"),
        severity="warning",
    )


async def setup(bot):
    await bot.add_cog(CasesUserCog(bot))
