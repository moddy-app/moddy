"""The path of one typed command, from the message to the callback.

``bot.text_commands.handle(message)`` is called for every message before the
legacy prefix commands. It answers ``False`` in a few dictionary lookups when
the message is not one of ours, so other bots sharing the prefix are left
alone: an unknown command is never answered.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, List, Optional, Tuple

import discord
from discord import app_commands

from actions.adapters.text import catalogue, permissions
from actions.adapters.text.catalogue import Entry, Match
from actions.adapters.text.interaction import TextInteraction, adopt
from actions.adapters.text.parser import UsageError, parse
from actions.adapters.text.replies import ReplyTracker
from utils.errors import Cooldown, ModdyError, NotFound
from utils.guild_language import guild_locale
from utils.prefix import DISABLED

logger = logging.getLogger("moddy.text_commands")

#: Commands one person may type in a window (a slash command has the client's
#: own friction; a pasted line has none, and its answers are public).
RATE, WINDOW = 6, 10.0
_RATE_MAX_USERS = 5000

_TYPES = (discord.MessageType.default, discord.MessageType.reply)


class TextCommands:
    """``bot.text_commands``."""

    def __init__(self, bot):
        self.bot = bot
        self.rules = permissions.CommandRules(bot)
        self.replies = ReplyTracker(bot)
        self._recent: Dict[int, List[float]] = {}

    # ------------------------------------------------------------------ #
    # Reading a message
    # ------------------------------------------------------------------ #

    async def _split(self, message: discord.Message) -> Optional[Tuple[str, str]]:
        """``(prefix, what follows)``, ``None`` when this is not a command."""
        prefixes = await self.bot.get_prefix(message)
        for prefix in prefixes:
            if message.content.startswith(prefix):
                rest = message.content[len(prefix):]
                # The mention accepts spaces before the name, a prefix does not.
                rest = rest.lstrip(" ") if prefix.startswith("<@") else rest
                return (prefix, rest) if rest and not rest[0].isspace() else None
        return None

    async def _match(self, message: discord.Message) -> Optional[Tuple[Match, str, str, str]]:
        """``(match, prefix, arguments, locale)`` of a command that exists here."""
        split = await self._split(message)
        if split is None:
            return None
        prefix, text = split
        words = text.split(maxsplit=3)
        guild = message.guild
        # Finding a command only needs a language to break ties; the server's
        # is read when the first word is really one of ours.
        if catalogue.resolve(self.bot, words[:1], "en-US") is None:
            return None
        if (await self.bot.text_setting(guild.id if guild else None)).mode == DISABLED:
            return None
        locale = await guild_locale(self.bot, guild) if guild else "en-US"
        match = catalogue.resolve(self.bot, words, locale)
        if match is None:
            return None
        known = match.entry or (match.children[0] if match.children else None)
        if known is None or not await catalogue.available(
                self.bot, known, guild.id if guild else None):
            return None
        rest = text
        for _ in range(match.words):
            rest = rest.lstrip().split(maxsplit=1)[1] if len(rest.split(maxsplit=1)) > 1 else ""
        # A mention is a prefix too, but nobody reads "<@123> ban" in a syntax.
        shown = prefix if not prefix.startswith("<@") else await self.shown_prefix(guild)
        return match, shown, rest, locale

    async def is_command(self, message: discord.Message) -> bool:
        """Whether ``message`` types a command that exists where it was written,
        for the listeners that must not take it for ordinary talk."""
        if not message.content or message.type not in _TYPES:
            return False
        return await self._match(message) is not None

    async def shown_prefix(self, guild: Optional[discord.Guild]) -> str:
        return await self.bot.guild_prefix(guild.id if guild else None)

    # ------------------------------------------------------------------ #
    # Entry points
    # ------------------------------------------------------------------ #

    async def handle(self, message: discord.Message) -> bool:
        """Run ``message`` if it is a command. ``True`` when it was one."""
        if message.author.bot or message.webhook_id or not message.content \
                or message.type not in _TYPES:
            return False
        found = await self._match(message)
        if found is None:
            return False
        match, prefix, line, locale = found
        command = match.entry.command if match.entry else match.children[0].command
        interaction = TextInteraction(self.bot, message, command, locale=locale,
                                      hand_off=self._post_open_button)
        if not self._may_talk(interaction):
            return True
        wait = self._throttle(message.author.id)
        with self.replies.running(message.id):
            if wait is None:
                await self._run(interaction, match, line, prefix=prefix, locale=locale,
                                message=message)
            elif wait:  # said once, then ignored until the window is over
                await self._fail(interaction, Cooldown(wait))
        return True

    async def is_command(self, message: discord.Message) -> bool:
        """Whether :meth:`handle` would take this line."""
        if message.author.bot or message.webhook_id or not message.content \
                or message.type not in _TYPES:
            return False
        return await self._match(message) is not None

    async def resume(self, interaction: discord.Interaction, message_id: int) -> None:
        """The click on the "Open" button: the same line, for real this time."""
        message = self.replies.kept.get(message_id) \
            or discord.utils.get(self.bot.cached_messages, id=message_id)
        if message is None:
            try:
                message = await interaction.channel.fetch_message(message_id)
            except discord.HTTPException:
                raise NotFound(key="text_message_gone") from None
        found = await self._match(message) if message.author.id == interaction.user.id else None
        if found is None or found[0].entry is None:
            raise NotFound(key="text_message_gone")
        match, prefix, line, locale = found
        adopt(interaction, match.entry.command)
        # The parser reads the files of the typed message.
        source = TextInteraction(self.bot, message, match.entry.command, locale=locale,
                                 hand_off=self._post_open_button)
        source.user = interaction.user  # the roles of now, not of the message
        await self._run(interaction, match, line, prefix=prefix, locale=locale,
                        message=message, source=source)

    # ------------------------------------------------------------------ #
    # Running
    # ------------------------------------------------------------------ #

    async def _run(self, interaction, match: Match, line: str, *, prefix: str, locale: str,
                   message: discord.Message, source: Optional[TextInteraction] = None) -> None:
        """Every gate Discord and discord.py put before a slash callback, then
        the callback. ``source`` is set when a click runs the line."""
        clicked = source is not None
        source = source or interaction
        entry = match.entry
        command = entry.command if entry else match.children[0].command
        try:
            # Suspensions, development mode, disabled cogs: the slash check.
            if not await self.bot.tree.interaction_check(interaction):
                return
            await permissions.check(self.rules, entry or match.children[0],
                                    interaction.user, message.channel)
            if entry is None:
                raise UsageError(None, "subcommand", prefix=prefix, group=match.group,
                                 children=tuple(match.children))
            values = await parse(source, entry, line, prefix=prefix, locale=locale)
            private = entry.surfaces.private
            for name in catalogue.HIDDEN_PARAMETERS & values.keys():
                values[name] = private
            interaction.namespace.__dict__.update(
                {p.name: values[p.name] for p in entry.parameters
                 if values[p.name] is not p.default})
            if not await command._check_can_run(interaction):
                raise app_commands.CheckFailure(f"The checks of {command.name!r} failed.")
            if private and not clicked:
                await interaction.hand_off()
                return
            if not clicked:
                interaction.can_hand_off = True
            await command._do_call(interaction, values)
        except asyncio.CancelledError:
            raise
        except (app_commands.AppCommandError, ModdyError) as exc:
            await self._fail(interaction, exc)
        except Exception as exc:  # noqa: BLE001 - ours, reported like the command's
            await self._fail(interaction, app_commands.CommandInvokeError(command, exc))
        else:
            if not getattr(interaction, "handed_off", False):
                self.bot.dispatch("app_command_completion", interaction, command)

    async def _fail(self, interaction, error: Exception) -> None:
        """The error path of the slash commands (never raises)."""
        interaction.command_failed = True
        if isinstance(interaction, TextInteraction):
            if interaction.handed_off:
                logger.warning("Text command %s failed after handing off: %s",
                               interaction.command.qualified_name, error)
                return
            interaction.can_hand_off = False
        await self.bot.on_app_command_error(interaction, error)

    async def _post_open_button(self, interaction: TextInteraction) -> None:
        from actions.adapters.text.views import OpenCommandView
        from utils.i18n import i18n

        message, entry = interaction.source, Entry(interaction.command)
        prefix = await self.shown_prefix(message.guild)
        view = OpenCommandView(
            f"{prefix}{entry.name}", message.author.id, message.id,
            private=entry.surfaces.private, locale=i18n.get_user_locale(interaction))
        card = await message.channel.send(
            view=view, allowed_mentions=discord.AllowedMentions.none(),
            **interaction.reply_options())
        await self.replies.record(message.id, card, message.channel.id)

    # ------------------------------------------------------------------ #
    # Guard rails
    # ------------------------------------------------------------------ #

    @staticmethod
    def _may_talk(interaction: TextInteraction) -> bool:
        """Silent where Moddy cannot answer, and where the server does not let
        this member use application commands (bots kept out of a channel)."""
        if interaction.guild is None:
            return True
        ours = interaction.app_permissions
        in_thread = isinstance(interaction.channel, discord.Thread)
        if not (ours.view_channel and (
                ours.send_messages_in_threads if in_thread else ours.send_messages)):
            return False
        theirs = interaction.permissions
        return theirs.administrator or theirs.use_application_commands

    def _throttle(self, user_id: int) -> Optional[float]:
        """``None``: go. Seconds to wait the first time over, then ``0``."""
        now = time.monotonic()
        if len(self._recent) > _RATE_MAX_USERS:
            self._recent = {u: s for u, s in self._recent.items() if s[-1] > now - WINDOW}
        stamps = [s for s in self._recent.get(user_id, ()) if s > now - WINDOW]
        self._recent[user_id] = stamps
        if len(stamps) > RATE:
            return 0.0
        stamps.append(now)
        return None if len(stamps) <= RATE else max(1.0, stamps[0] + WINDOW - now)
