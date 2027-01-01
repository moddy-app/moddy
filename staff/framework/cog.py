"""
StaffCommandsRouter — the single dispatcher cog for the staff command system.

Responsibilities:
- Discover and build all staff commands (what can be typed, what card buttons
  run, slash groups).
- Publish ``/team`` and ``/dev`` on ``bot.staff_slash_groups`` so the per-guild
  sync (see ``bot.py``) can register them on OFFICIAL guilds only.
- Route message commands (``@Moddy t.user 123``, ``@Moddy d.jsk …``).
- Provide the slash runner (``/team user``) with the shared ``incognito`` flag.
- Centralize permission checks, audit logging and error handling so individual
  commands stay focused on their behaviour.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from staff.base import StaffCommandsCog
from staff.framework import design, registry
from staff.framework.context import StaffContext, resolve_message_locale
from utils import staff_permissions as _perms_module
from utils import staff_logger as _staff_logger_module
from utils import staff_badges
from utils.staff_permissions import CommandType
from utils.i18n import t

from staff.framework.parsing import parse_user_id
from staff.framework.typed import TYPED, USER_OBJECT, typed_words

logger = logging.getLogger("moddy.staff.router")


class StaffCommandsRouter(StaffCommandsCog):
    """Dispatches every migrated staff command across message + slash."""

    def __init__(self, bot):
        super().__init__(bot)
        #: What people type: ``("staff", "user") -> command``.
        self.message_index = {}
        #: Every command by identity, for the card buttons.
        self.actions = {}
        self.groups = []

    async def setup(self):
        """Discover commands and register the slash groups on the bot."""
        registry.discover_commands()
        self.message_index, self.actions, self.groups = registry.build(
            self.bot, self._run_slash, self._may_run)
        self.bot.staff_slash_groups = self.groups
        self.bot.staff_router = self
        logger.info("Staff router ready: %d command(s), %d of them typed",
                    len(self.actions), sum(c.exposed for c in self.actions.values()))

    async def cog_unload(self):
        # Drop our slash groups so a reload doesn't leave stale references.
        if getattr(self.bot, "staff_slash_groups", None) is self.groups:
            self.bot.staff_slash_groups = []
        if getattr(self.bot, "staff_router", None) is self:
            self.bot.staff_router = None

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
        """Every bot answers its own mention (Moddy, a test bot, a mini-bot)."""
        if not self.bot.user:
            return None
        return self._permissions().parse_staff_command(content, bot_id=self.bot.user.id)

    async def _unknown_command(self, message, command_type, command_name: str, locale: str) -> None:
        await self.reply_with_tracking(message, design.error(
            t("staff.common.unknown_command.title", locale=locale),
            t("staff.common.unknown_command.description", locale=locale,
              command=f"{command_type.value}.{command_name}"),
        ))

    async def load_access(self, user_id: int):
        """What this person may do, read now (``StaffAccess``)."""
        return await self._permissions().load_access(user_id)

    async def _may_run(self, command, user_id: int) -> bool:
        access = await self.load_access(user_id)
        return not access.refusal(command.command_type, command.name, command.permission)

    # --- message transport -------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not self._permissions() or not self.bot.db:
            return
        parsed = self._parse(message.content)
        if not parsed:
            return
        command_type, command_name, args = parsed
        command = self.message_index.get((command_type.value, command_name))
        if command is None and "." in command_name:
            # The same family written with a dot, as in the docs: "mod.case.create …".
            command = self.message_index.get(
                (command_type.value, command_name.replace(".", " ").lower()))
        if command is None:
            # A family of actions: "mod.case create …".
            word, _, rest = args.strip().partition(" ")
            command = self.message_index.get(
                (command_type.value, f"{command_name} {word.lower()}"))
            if command is not None:
                args = rest.strip()
        # The hub (/team) is typed with the team prefix: @Moddy t.help.
        if command is None and command_type is CommandType.TEAM:
            command = self.message_index.get((CommandType.STAFF.value, command_name))

        locale = resolve_message_locale(self.bot, message.author.id, message.guild)
        try:
            access = await self.load_access(message.author.id)
        except Exception as exc:  # noqa: BLE001 - permission store (database) unreachable
            logger.error("Staff permission check failed for %s.%s: %s",
                         command_type.value, command_name, exc)
            self.begin_command(message)
            await self.reply_with_tracking(message, design.error(
                t("staff.common.error.title", locale=locale),
                t("staff.common.error.description", locale=locale),
            ))
            return

        # Tracked from here on, before anything is sent: a command deleted
        # before its first reply must still take that reply with it.
        self.begin_command(message)

        if command is None:
            await self._unknown_command(message, command_type, command_name, locale)
            return
        reason = access.refusal(command.command_type, command.name, command.permission)
        if reason:
            await self.reply_with_tracking(message, design.permission_denied(locale, reason))
            return

        try:
            options = command.parse_message(args)
        except Exception:
            options = {}
        ctx = StaffContext.from_message(self.bot, command, message, options, args, cog=self)
        ctx.access = access
        if command.identity in USER_OBJECT:
            user = await self._typed_user(options.get("user"))
            if user is None:
                await self.reply_with_tracking(message, design.invalid_usage(
                    locale, f"@{self.bot.user.display_name} {typed_words(command)} "
                            f"{TYPED[command.identity]}"))
                return
            options["user"] = user
        await self._invoke(command, ctx)

    async def _typed_user(self, value):
        """The account behind a typed mention or id, ``None`` when there is none."""
        user_id = parse_user_id(str(value or ""))
        if not user_id:
            return None
        try:
            return self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
        except discord.HTTPException:
            return None

    # --- slash transport ---------------------------------------------------

    async def _run_slash(self, command, interaction: discord.Interaction, options: dict, incognito: bool):
        access = await self.load_access(interaction.user.id)
        ctx = StaffContext.from_interaction(self.bot, command, interaction, options, incognito, cog=self)
        ctx.access = access
        reason = access.refusal(command.command_type, command.name, command.permission)
        if reason:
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
            from utils.errors import ModdyError
            if ctx.is_slash and isinstance(exc, ModdyError):
                raise  # expected: the global handler shows its card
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
    await staff_badges.load(bot)
    cog = StaffCommandsRouter(bot)
    await cog.setup()
    await bot.add_cog(cog)
