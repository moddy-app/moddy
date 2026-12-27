"""``/backup``: save a server, and apply a backup here or on another server.

One command, one private message: everything else is on its buttons
(``utils/backup_views.py``), which go through ``services/backup_actions.py``.
The loop reports the runs a restart cut short, and ``handle_backend_task``
does what the dashboard asks on ``moddy:tasks``. See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions import runner
from actions.spec import ActionContext, Actor
from moddy.app_commands import answer_on_click
from services.server_backup_service import BackupError, BackupService
from utils import step_icons
from utils.backup_views import home
from utils.errors import MissingPermissions
from utils.i18n import i18n
from utils.members import get_or_fetch_member

HELP_CATEGORY = "server"

logger = logging.getLogger("moddy.cogs.server_backups")

SWEEP_SECONDS = 60
#: ``moddy:tasks`` type -> action.
TASKS = {"backup_create": "backups.create", "backup_preview": "backups.preview",
         "backup_restore": "backups.restore", "backup_stop": "backups.stop",
         "backup_delete": "backups.delete",
         "backup_template": "backups.template",
         "backup_template_publish": "backups.template_publish",
         "backup_template_edit": "backups.template_edit",
         "backup_template_delete": "backups.template_delete"}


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
        if await answer_on_click(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = await home(interaction, i18n.get_user_locale(interaction))
        if view is not None:
            await interaction.followup.send(view=view, ephemeral=True)

    # ------------------------------------------------------------------ #
    # Dashboard (moddy:tasks)
    # ------------------------------------------------------------------ #

    @staticmethod
    def handles(task_type: str) -> bool:
        return task_type in TASKS

    async def handle_backend_task(self, task_type: str, guild_id: int,
                                  payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run an action for ``payload["actor_id"]``: same checks as in Discord."""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return {"ok": False, "error": "guild_not_found"}
        try:
            member = await get_or_fetch_member(guild, int(payload["actor_id"]))
        except (KeyError, TypeError, ValueError):
            member = None
        if member is None:
            return {"ok": False, "error": "actor_not_found"}
        params = {k: v for k, v in payload.items() if k in (
            "name", "description", "code", "elements", "replace", "confirm_name", "digest", "job_id") and v is not None}
        ctx = ActionContext(bot=self.bot, guild=guild, channel=None, locale=payload.get("locale"),
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        result = await runner.run(TASKS[task_type], ctx, params)
        if result.ok:
            return {"ok": True, "data": result.data}
        return {"ok": False, "error": result.reason_code or result.status,
                "error_info": result.reason_vars}


async def setup(bot):
    await bot.add_cog(ServerBackups(bot))
