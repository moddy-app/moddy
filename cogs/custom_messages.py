"""``/message`` leads to the dashboard, where messages are written, and
``handle_backend_task`` posts and edits what the dashboard asks for on
``moddy:tasks``, through ``services/custom_message_actions.py``.
See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

from typing import Any, Dict

import discord
from discord import app_commands
from discord.ext import commands

from actions import runner
from actions.spec import ActionContext, Actor
from services.custom_message_service import CustomMessageService, resolve_channel
from utils.custom_message_views import dashboard_card
from utils.errors import MissingPermissions
from utils.i18n import i18n
from utils.members import get_or_fetch_member

HELP_CATEGORY = "server"

#: ``moddy:tasks`` type -> action.
TASKS = {"custom_message_send": "custom_messages.send", "custom_message_edit": "custom_messages.edit"}


class CustomMessages(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.custom_messages = CustomMessageService(bot)

    @app_commands.command(name="message", description="Post and edit messages as Moddy")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def message(self, interaction: discord.Interaction):
        if not interaction.permissions.manage_guild:
            raise MissingPermissions(["manage_guild"])
        await interaction.response.send_message(
            view=dashboard_card(interaction.guild_id, i18n.get_user_locale(interaction)),
            ephemeral=True)

    # -- dashboard (moddy:tasks) ------------------------------------------- #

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
        try:
            channel = await resolve_channel(guild, int(payload["channel_id"]))
        except (KeyError, TypeError, ValueError):
            channel = None
        if channel is None:
            return {"ok": False, "error": "channel_unknown"}
        params = {"message": payload.get("message")}
        if task_type == "custom_message_edit":
            params["message_id"] = payload.get("message_id")
        ctx = ActionContext(bot=self.bot, guild=guild, channel=channel,
                            locale=payload.get("locale"),
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        result = await runner.run(TASKS[task_type], ctx, params)
        if result.ok:
            return {"ok": True, "data": result.data}
        return {"ok": False, "error": result.reason_code or result.status,
                "error_info": result.reason_vars}


async def setup(bot):
    await bot.add_cog(CustomMessages(bot))
