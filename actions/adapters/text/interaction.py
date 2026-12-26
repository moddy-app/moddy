"""A typed message, seen by a command callback as its interaction.

``TextInteraction`` offers the part of ``discord.Interaction`` the commands
use, answered with ordinary messages:

=============================  ============================================
``response.defer()``           "Moddy is typing…"
``response.send_message()``    a reply to the message
``edit_original_response()``   edits that reply, or sends it
``followup.send()``            the next message
``response.send_modal()``      impossible in text -> :meth:`hand_off`
a private answer with buttons  must stay private -> :meth:`hand_off`
=============================  ============================================

Handing off posts an "Open" button only the author can use; the click runs the
same line again with a real interaction (``dispatcher.resume``).
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, Optional

import discord
from discord import ui
from discord.utils import MISSING

from moddy.next_components import OverflowMenu

logger = logging.getLogger("moddy.text_commands.interaction")

_SEND = ("content", "embed", "embeds", "file", "files", "view", "allowed_mentions",
         "suppress_embeds", "delete_after", "poll", "tts", "silent")
_EDIT = ("content", "embed", "embeds", "attachments", "view", "allowed_mentions",
         "suppress_embeds", "delete_after")


def _clean(values: Dict[str, Any], allowed) -> Dict[str, Any]:
    return {k: v for k, v in values.items() if k in allowed and v is not MISSING}


def is_interactive(view: Any) -> bool:
    """Whether a view holds something to click other than a link."""
    if view is None or view is MISSING:
        return False
    walk = getattr(view, "walk_children", None)
    for item in (walk() if walk else getattr(view, "children", ())):
        if isinstance(item, ui.DynamicItem):
            item = item.item
        if isinstance(item, ui.Button):
            if not item.url:
                return True
        elif isinstance(item, OverflowMenu) or (
                isinstance(item, ui.Item) and item.is_dispatchable()):
            return True
    return False


class TextInteraction:
    """See the module docstring. Built by the dispatcher only."""

    is_text_interaction = True

    def __init__(self, bot, message: discord.Message, command, *, locale: str, hand_off):
        self.client = bot
        self.source = message
        self.command = command
        self.namespace = SimpleNamespace()
        self.id, self.created_at = message.id, message.created_at
        self.type = discord.InteractionType.application_command
        self.user, self.guild, self.channel = message.author, message.guild, message.channel
        self.locale = self.guild_locale = locale
        self.application_id = bot.application_id
        self.extras: Dict[str, Any] = {"surface": "text"}
        self.data: Dict[str, Any] = {"name": command.qualified_name, "type": 1}
        self.message = None      # like every command interaction
        self.token = None
        self.command_failed = False
        self.entitlements: list = []
        self.context = discord.app_commands.AppCommandContext(
            guild=message.guild is not None, dm_channel=message.guild is None)
        self.response = _Response(self)
        self.followup = _Followup(self)

        self._hand_off = hand_off
        #: Off while an error or a refusal is being shown: a card with a button
        #: is then the answer itself, not something to open privately.
        self.can_hand_off = False
        self.handed_off = False
        self._answer: Optional[discord.Message] = None
        self._deferred_private = False

    # -- what the callbacks read ------------------------------------------- #

    @property
    def guild_id(self) -> Optional[int]:
        return self.guild.id if self.guild else None

    @property
    def channel_id(self) -> int:
        return self.channel.id

    @property
    def permissions(self) -> discord.Permissions:
        return self._permissions_of(self.user)

    @property
    def app_permissions(self) -> discord.Permissions:
        return self._permissions_of(self.guild.me if self.guild else self.client.user)

    def _permissions_of(self, who) -> discord.Permissions:
        try:
            return self.channel.permissions_for(who)
        except discord.ClientException:  # a thread whose parent is not cached
            return discord.Permissions.none()

    @property
    def filesize_limit(self) -> int:
        return self.guild.filesize_limit if self.guild else discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES

    def is_expired(self) -> bool:
        return False

    def is_guild_integration(self) -> bool:
        return self.guild is not None

    def is_user_integration(self) -> bool:
        return False

    # -- handing off -------------------------------------------------------- #

    async def hand_off(self) -> None:
        """Continue this command from a click. Nothing is answered after that."""
        if not self.handed_off:
            self.handed_off = True
            try:
                await self._hand_off(self)
            except BaseException:
                self.handed_off = False  # no button was posted: the error is
                raise

    # -- answering ---------------------------------------------------------- #

    async def _send(self, *, ephemeral: bool = False, **kwargs) -> Optional[discord.Message]:
        if self.handed_off:
            return None
        # As on Discord, the first message after a private defer is private.
        private = ephemeral or (self._deferred_private and self._answer is None)
        if private and self.can_hand_off and is_interactive(kwargs.get("view")):
            await self.hand_off()
            return None
        kwargs = _clean(kwargs, _SEND)
        kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
        if self._answer is None:
            # Not `reply()`: the command may have deleted its own message (/clear).
            kwargs.update(self.reply_options())
        sent = await self.channel.send(**kwargs)
        self._answer = self._answer or sent
        await self.client.text_commands.replies.record(self.source.id, sent, self.channel.id)
        return sent

    def reply_options(self) -> Dict[str, Any]:
        """``channel.send`` options that make a message answer the typed one."""
        if self.guild is not None and not self.app_permissions.read_message_history:
            return {}  # Discord refuses a reply without it
        return {"reference": self.source.to_reference(fail_if_not_exists=False),
                "mention_author": False}

    async def original_response(self) -> discord.Message:
        if self._answer is None:
            raise discord.ClientException("the command has not answered yet")
        return self._answer

    async def edit_original_response(self, **kwargs) -> Optional[discord.Message]:
        if self.handed_off:
            return None
        if self._answer is None:
            files = [f for f in kwargs.pop("attachments", None) or ()
                     if isinstance(f, discord.File)]
            kwargs = {k: v for k, v in kwargs.items() if v is not None}
            return await self._send(**kwargs, **({"files": files} if files else {}))
        if self._deferred_private and self.can_hand_off and is_interactive(kwargs.get("view")):
            await self._answer.delete()
            await self.hand_off()
            return None
        self._answer = await self._answer.edit(**_clean(kwargs, _EDIT))
        return self._answer

    async def delete_original_response(self) -> None:
        if self._answer is not None:
            await self._answer.delete()


class _Response:
    """``interaction.response``."""

    def __init__(self, parent: TextInteraction):
        self._parent = parent
        self._done = False

    def is_done(self) -> bool:
        return self._done

    @property
    def type(self) -> Optional[discord.InteractionResponseType]:
        return discord.InteractionResponseType.channel_message if self._done else None

    def _claim(self) -> None:
        if self._done:
            raise discord.InteractionResponded(self._parent)
        self._done = True

    async def defer(self, *, ephemeral: bool = False, thinking: bool = False) -> None:
        self._claim()
        self._parent._deferred_private = ephemeral
        try:
            await self._parent.channel.typing()
        except discord.HTTPException as exc:
            logger.debug("Could not show the typing indicator: %s", exc)

    async def send_message(self, content: Any = None, **kwargs) -> None:
        self._claim()
        self._parent._deferred_private = bool(kwargs.get("ephemeral"))
        if content is not None:
            kwargs["content"] = content
        await self._parent._send(**kwargs)

    async def edit_message(self, **kwargs) -> None:
        self._claim()
        await self._parent.edit_original_response(**kwargs)

    async def send_modal(self, modal: ui.Modal, /) -> None:
        self._claim()
        await self._parent.hand_off()


class _Followup:
    """``interaction.followup``."""

    def __init__(self, parent: TextInteraction):
        self._parent = parent

    async def send(self, content: Any = MISSING, *, wait: bool = False,
                   **kwargs) -> Optional[discord.Message]:
        if content is not MISSING:
            kwargs["content"] = content
        return await self._parent._send(**kwargs)


def adopt(interaction: discord.Interaction, command) -> None:
    """Make a click on the "Open" button behave like the slash command.

    Everything downstream (deferring, editing the answer, "is this card mine")
    depends on the interaction being a command and not a component of the
    public message the button sits on.
    """
    interaction.type = discord.InteractionType.application_command
    interaction.message = None
    interaction._cs_command = command
    interaction._cs_namespace = SimpleNamespace()
    interaction.extras["surface"] = "text"
