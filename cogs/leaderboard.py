"""``/leaderboard``: one command for the levels and the money of a server.

Published where Levels or Economy is active (or both).
"""

from __future__ import annotations

from typing import Literal, Optional

import discord
from discord import app_commands

from modules import economy, levels
from utils.i18n import i18n, t
from utils.leaderboard_views import active_kinds, load
from utils.errors import build_error_card
from moddy.app_commands import surfaces

Board = Literal["levels", "money"]


@app_commands.command(name="leaderboard",
                      description="Show the most active or the richest members of the server")
@surfaces(aliases=("lb", "top"))
@app_commands.guild_only()
@app_commands.describe(ranking="Levels or money")
async def leaderboard_command(interaction: discord.Interaction, ranking: Optional[Board] = None):
    await interaction.response.defer(thinking=True)
    if ranking is not None:
        kind = "economy" if ranking == "money" else "levels"
    else:
        kinds = await active_kinds(interaction.client, interaction.guild_id)
        if not kinds:       # both were just turned off
            locale = i18n.get_user_locale(interaction)
            await interaction.followup.send(view=build_error_card(
                t("actions.slash.refused", locale=locale),
                t("commands.leaderboard.none", locale=locale), severity="warning"))
            return
        kind = kinds[0]
    _, view = await load(interaction, kind)
    await interaction.followup.send(view=view, allowed_mentions=discord.AllowedMentions.none())


#: Added by cogs/levels.py and cogs/economy.py to the commands of their module.
MODULES = (levels.MODULE_ID, economy.MODULE_ID)


async def setup(bot):
    """Nothing to load: see :data:`MODULES`."""
