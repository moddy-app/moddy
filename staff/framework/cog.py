"""
StaffCommandsRouter — the single dispatcher cog for the staff command system.

Responsibilities:
- Discover and build all staff commands (message index + slash groups).
- Publish the slash groups on ``bot.staff_slash_groups`` so the per-guild sync
  (see ``bot.py``) can register them on OFFICIAL guilds only.
- Route message commands (``@Moddy d.jsk …``) to the right command.
- Provide the slash runner (``/dev jsk …``) with the shared ``incognito`` flag.
- Centralize permission checks, audit logging and error handling so individual
  commands stay focused on their behaviour.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from staff.base import StaffCommandsCog
from staff.framework import design, registry
from staff.framework.context import StaffContext
from staff.framework.routing import Route, claims_message, staff_content
from utils import staff_permissions as _perms_module
from utils import staff_logger as _staff_logger_module
from utils.staff_permissions import CommandType
from utils.i18n import t

logger = logging.getLogger("moddy.staff.router")


class StaffCommandsRouter(StaffCommandsCog):
    """Dispatches every migrated staff command across message + slash."""

    def __init__(self, bot):
        super().__init__(bot)
        self.message_index = {}
        self.subgroup_index = {}
        self.groups = []
        # Types fully owned by the new framework. Message commands of these
        # types are handled here; legacy cogs keep handling the rest.
        self.owned_types = set()

    async def setup(self):
        """Discover commands and register the slash groups on the bot."""
        registry.discover_commands()
        self.message_index, self.subgroup_index, self.groups = registry.build(self.bot, self._run_slash)
        self.owned_types = {ct for (ct, _) in self.message_index} | {ct for (ct, _) in self.subgroup_index}
        self.bot.staff_slash_groups = self.groups
        all_cmds = set(map(id, self.message_index.values()))
        for bucket in self.subgroup_index.values():
            all_cmds |= set(map(id, bucket.values()))
        logger.info("Staff router ready: %d command(s), %d slash group(s)", len(all_cmds), len(self.groups))

    def is_migrated(self, type_value: str, command_name: str) -> bool:
        """True if a (type, name) command has been migrated to the framework.

        Legacy cogs call this to defer migrated commands and avoid double
        dispatch. ``command_name`` may be a flat command or a sub-group name.
        """
        return ((type_value, command_name) in self.message_index
                or (type_value, command_name) in self.subgroup_index)

    async def cog_unload(self):
        # Drop our slash groups so a reload doesn't leave stale references.
        if getattr(self.bot, "staff_slash_groups", None) is self.groups:
            self.bot.staff_slash_groups = []

    # --- permission helpers ------------------------------------------------

    @staticmethod
    def _permissions():
        # Read at call time: the manager is created after this module may have
        # been imported (and the mini-bots process creates its own).
        return _perms_module.staff_permissions

    def _staff_logger(self):
        # A mini-bot logs under its own name (MiniBotClient.staff_logger).
        return getattr(self.bot, "staff_logger", None) or _staff_logger_module.staff_logger

    def _parse(self, content: str):
        """Moddy answers its historical mention; a mini-bot answers its own."""
        perms = self._permissions()
        if getattr(self.bot, "app_id", None) and self.bot.user:
            return perms.parse_staff_command(content, bot_id=self.bot.user.id)
        return perms.parse_staff_command(content)

    async def _unknown_command(self, message, command_type, command_name: str) -> None:
        await self.reply_with_tracking(message, design.error(
            t("staff.common.unknown_command.title", locale="en-US"),
            t("staff.common.unknown_command.description", locale="en-US",
              command=f"{command_type.value}.{command_name}"),
        ))

    async def _has_permission(self, command, user_id: int) -> tuple[bool, str]:
        allowed, reason = await self._permissions().check_command_permission(
            user_id, command.command_type, command.name
        )
        if not allowed:
            return False, reason
        # Optional fine-grained permission node.
        node = getattr(command, "permission", None)
        if node and not await self._has_node(user_id, node):
            return False, t("staff.common.permission_denied.description", locale="en-US")
        return True, ""

    async def _has_node(self, user_id: int, node: str) -> bool:
        # Shared with persistent components that re-check on every click.
        from utils.staff_permissions import has_staff_node
        return await has_staff_node(self.bot, user_id, node)

    # --- message transport -------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not self._permissions() or not self.bot.db:
            return
        parsed = self._parse(staff_content(self.bot, message))
        if not parsed:
            return
        command_type, command_name, args = parsed

        # Only handle types owned by the new framework; legacy cogs handle others.
        if command_type.value not in self.owned_types:
            return

        # Shades routing (PLAN §4.1 bis): staff syntax from a non-staff author
        # goes to the shade when it listens in this guild. Shades not
        # listening -> STAFF, exactly the previous behaviour.
        if await claims_message(self.bot, message) is Route.SHADE:
            return

        # Tracked from here on, before anything is sent: a command deleted
        # before its first reply must still take that reply with it.
        self.begin_command(message)

        # Flat command, or a sub-group command (`mod.case create ...`).
        command = self.message_index.get((command_type.value, command_name))
        raw_args = args
        if command is None:
            bucket = self.subgroup_index.get((command_type.value, command_name))
            if not bucket:
                # Owned type but unknown command — the legacy cog is gone.
                await self._unknown_command(message, command_type, command_name)
                return
            parts = (args or "").split(maxsplit=1)
            sub = parts[0].lower() if parts else ""
            raw_args = parts[1] if len(parts) > 1 else ""
            command = bucket.get(sub)
            if command is None:
                subs = ", ".join(f"`{s}`" for s in sorted({c.name for c in bucket.values()}))
                await self.reply_with_tracking(message, design.error(
                    t("staff.common.unknown_subcommand.title", locale="en-US"),
                    t("staff.common.unknown_subcommand.description", locale="en-US",
                      group=f"{command_type.value}.{command_name}", subs=subs),
                ))
                return

        try:
            allowed, reason = await self._has_permission(command, message.author.id)
        except Exception as exc:  # noqa: BLE001 - permission store (database) unreachable
            logger.error("Staff permission check failed for %s.%s: %s",
                         command_type.value, command_name, exc)
            await self.reply_with_tracking(message, design.error(
                t("staff.common.error.title", locale="en-US"),
                t("staff.common.error.description", locale="en-US"),
            ))
            return
        if not allowed:
            await self.reply_with_tracking(message, design.permission_denied("en-US", reason))
            return

        try:
            options = command.parse_message(raw_args)
        except Exception:
            options = {}
        ctx = StaffContext.from_message(self.bot, command, message, options, raw_args, cog=self)
        await self._invoke(command, ctx)

    # --- slash transport ---------------------------------------------------

    async def _run_slash(self, command, interaction: discord.Interaction, options: dict, incognito: bool):
        allowed, reason = await self._has_permission(command, interaction.user.id)
        ctx = StaffContext.from_interaction(self.bot, command, interaction, options, incognito, cog=self)
        if not allowed:
            await interaction.response.send_message(
                view=design.permission_denied(ctx.locale, reason), ephemeral=True
            )
            return
        # Before the staff-log write below, not after: that write is itself part
        # of what used to blow the 3 s response budget.
        if getattr(command, "defer", False):
            await ctx.defer()
        await self._invoke(command, ctx)

    # --- shared invocation -------------------------------------------------

    async def _invoke(self, command, ctx: StaffContext):
        staff_logger = self._staff_logger()
        if staff_logger:
            try:
                await staff_logger.log_command(
                    command.command_type.value, command.name, ctx.author,
                    args=command.log_args(ctx), target_server=ctx.guild,
                )
            except Exception as exc:  # pragma: no cover - logging must never break commands
                logger.debug("staff log failed for %s.%s: %s", command.command_type.value, command.name, exc)

        try:
            await command.execute(ctx)
        except Exception as exc:
            logger.error("Error in staff command %s.%s: %s",
                         command.command_type.value, command.name, exc, exc_info=True)
            # For a not-yet-answered slash, let the global handler produce the
            # standard error view (and capture to Sentry).
            if ctx.is_slash and not ctx.interaction.response.is_done():
                raise
            try:
                await ctx.send(view=design.error(
                    t("staff.common.error.title", locale=ctx.locale),
                    t("staff.common.error.description", locale=ctx.locale),
                ))
            except Exception:
                pass


async def setup(bot):
    cog = StaffCommandsRouter(bot)
    await cog.setup()
    await bot.add_cog(cog)
