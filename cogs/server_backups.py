"""``/backup create | load | info | list | delete | template`` — server backups.

Thin commands: everything goes through ``services/backup_actions.py``, every
answer is private. The loop reports the restorations a restart cut short, and
``handle_backend_task`` runs what the dashboard asks on ``moddy:tasks``.
See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions import runner
from actions.adapters.slash import run_interaction
from actions.spec import ActionContext, Actor
from services.server_backup_service import BackupError, BackupService, ref_of
from utils.backup_views import (
    CreateModal, build_delete, build_list, build_template, refusal, send_card,
)
from utils.errors import MissingPermissions, build_error_card
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.cogs.server_backups")

SWEEP_SECONDS = 60
#: ``moddy:tasks`` type -> action.
TASKS = {"backup_create": "backups.create", "backup_preview": "backups.preview",
         "backup_restore": "backups.restore", "backup_delete": "backups.delete",
         "backup_template": "backups.template",
         "backup_template_publish": "backups.template_publish",
         "backup_template_edit": "backups.template_edit",
         "backup_template_delete": "backups.template_delete"}


async def _autocomplete(interaction: discord.Interaction, current: str
                        ) -> List[app_commands.Choice[str]]:
    """The backups of this server. A code from elsewhere is simply typed."""
    if interaction.guild_id is None or not interaction.permissions.administrator:
        return []
    try:
        rows = await interaction.client.backups.db.list(interaction.guild_id)
    except Exception as exc:  # noqa: BLE001 - suggestions only
        logger.debug("Backup suggestions unavailable: %s", exc)
        return []
    needle = (current or "").lower()
    return [app_commands.Choice(name=f"{r['name']} · {r['created_at']:%Y-%m-%d %H:%M}"[:100],
                                value=ref_of(r)) for r in rows if needle in r["name"].lower()][:25]


@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
class ServerBackups(commands.GroupCog, group_name="backup",
                    group_description="Save and restore the structure of the server"):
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

    @app_commands.command(name="create", description="Save the structure of this server")
    async def create(self, interaction: discord.Interaction):
        if not interaction.permissions.administrator:
            raise MissingPermissions(["administrator"])
        await interaction.response.send_modal(
            CreateModal(self.bot, i18n.get_user_locale(interaction)))

    @app_commands.command(name="load", description="Restore a backup or a Discord template here")
    @app_commands.describe(code="Backup code, or link of a Discord server template")
    @app_commands.autocomplete(code=_autocomplete)
    async def load(self, interaction: discord.Interaction, code: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await send_card(interaction, code, i18n.get_user_locale(interaction))

    @app_commands.command(name="info", description="See what a backup contains")
    @app_commands.describe(code="Backup code, or link of a Discord server template")
    @app_commands.autocomplete(code=_autocomplete)
    async def info(self, interaction: discord.Interaction, code: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await send_card(interaction, code, i18n.get_user_locale(interaction))

    @app_commands.command(name="list", description="The backups of this server")
    async def list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        locale = i18n.get_user_locale(interaction)
        result = await run_interaction(interaction, "backups.list")
        view = (build_list(result.native["rows"], result.native["limit"], locale) if result.ok
                else refusal(result, locale))
        await interaction.followup.send(view=view, ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="delete", description="Delete a backup of this server")
    @app_commands.describe(code="The backup to delete")
    @app_commands.autocomplete(code=_autocomplete)
    async def delete(self, interaction: discord.Interaction, code: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        locale = i18n.get_user_locale(interaction)
        result = await run_interaction(interaction, "backups.show", code=code)
        if not result.ok:
            view = refusal(result, locale)
        elif result.native.kind == "template" or result.native.guild_id != interaction.guild_id:
            view = build_error_card(t("commands.backup.refused", locale=locale),
                                    t("actions.reasons.backup_unknown", locale=locale),
                                    severity="warning")
        else:
            view = build_delete(result.native.ref, 0, locale, result.native.name)
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="template", description="Manage the Discord template of this server")
    async def template(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        locale = i18n.get_user_locale(interaction)
        result = await run_interaction(interaction, "backups.template")
        await interaction.followup.send(ephemeral=True, view=build_template(result.native, locale)
                                        if result.ok else refusal(result, locale))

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
            "name", "description", "code", "elements", "replace", "confirm_name", "digest") and v is not None}
        ctx = ActionContext(bot=self.bot, guild=guild, channel=None, locale=payload.get("locale"),
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        result = await runner.run(TASKS[task_type], ctx, params)
        if result.ok:
            return {"ok": True, "data": result.data}
        return {"ok": False, "error": result.reason_code or result.status,
                "error_info": result.reason_vars}


async def setup(bot):
    await bot.add_cog(ServerBackups(bot))
