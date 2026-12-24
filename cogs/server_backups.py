"""``/backup``: save a server, and apply a backup here or on another server.

One command, one private message: everything else is on its buttons
(``utils/backup_views.py``), which go through ``services/backup_actions.py``.
The loop reports the runs a restart cut short. See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.server_backup_service import BackupError, BackupService
from utils import step_icons
from utils.backup_views import home
from utils.errors import MissingPermissions
from utils.i18n import i18n

logger = logging.getLogger("moddy.cogs.server_backups")

SWEEP_SECONDS = 60


class ServerBackups(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.service = bot.backups = BackupService(bot)

    async def cog_load(self):
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    @tasks.loop(seconds=SWEEP_SECONDS)
    async def sweep(self):
        try:
            await self.service.sweep()
        except BackupError:
            pass                                     # database down: next minute
        except Exception:  # noqa: BLE001 - a raised exception would stop the loop
            logger.exception("Interrupted restorations not checked")

    @sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()
        await step_icons.load(self.bot)

    @app_commands.command(name="backup", description="Save this server, or apply a backup to it")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def backup(self, interaction: discord.Interaction):
        if not interaction.permissions.administrator:
            raise MissingPermissions(["administrator"])
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = await home(interaction, i18n.get_user_locale(interaction))
        if view is not None:
            await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ServerBackups(bot))
