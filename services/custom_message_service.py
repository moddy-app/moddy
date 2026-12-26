"""Posting and editing a custom message (MDY-231).

``/message``, its buttons and the dashboard all end here, through the actions of
``services/custom_message_actions.py``. See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional

import discord

from core.custommessages import model
from utils.bot_permissions import channel_missing
from utils.custom_message_views import layout

logger = logging.getLogger("moddy.services.custom_messages")

#: Where a custom message can be posted: anything with a chat that is not a
#: forum (a forum takes posts, not messages).
CHANNEL_TYPES = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)


class MessageError(Exception):
    """A refusal with a code under ``custom_messages.errors``."""

    def __init__(self, code: str, **info: Any):
        super().__init__(code)
        self.code = code
        self.info = info


def allowed_mentions(member: discord.Member, channel, message: model.CustomMessage
                     ) -> discord.AllowedMentions:
    """Ping only what the author could ping by writing the message themselves."""
    everyone = bool(channel.permissions_for(member).mention_everyone)
    roles: Any = True
    if not everyone:
        found = (channel.guild.get_role(i) for i in model.role_mentions(message))
        roles = [role for role in found if role is not None and role.mentionable]
    return discord.AllowedMentions(everyone=everyone, roles=roles, users=True,
                                   replied_user=False)


def bot_gaps(channel, *, editing: bool = False) -> List[str]:
    """What Moddy is missing to post (or edit) in ``channel``."""
    keys = ["view_channel", "read_message_history"] if editing else ["view_channel",
                                                                     "send_messages"]
    return channel_missing(channel, channel.guild.me, keys)


def check_channel_type(channel) -> None:
    if not isinstance(channel, CHANNEL_TYPES):
        raise MessageError("channel_type")


async def resolve_channel(guild: discord.Guild, channel_id: int):
    """The channel or thread ``channel_id`` of this server, or ``None``.

    An archived thread is not cached: it is asked to Discord.
    """
    channel = guild.get_channel_or_thread(channel_id)
    if channel is not None:
        return channel
    try:
        channel = await guild.fetch_channel(channel_id)
    except (discord.HTTPException, discord.InvalidData):
        return None
    return channel if channel.guild.id == guild.id else None


class CustomMessageService:
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        db = self.bot.db
        if db is None or getattr(db, "pool", None) is None:
            raise MessageError("unavailable")
        return db

    async def send(self, guild: discord.Guild, member: discord.Member, channel,
                   payload: Any, *, source: str = "command") -> discord.Message:
        check_channel_type(channel)
        message = _parse(payload)
        db = self.db  # no send we could not record: it could never be edited
        try:
            sent = await channel.send(view=layout(message),
                                      allowed_mentions=allowed_mentions(member, channel, message))
        except discord.HTTPException as error:
            _rejected(error)
            raise
        try:
            await db.save_custom_message(sent.id, guild.id, channel.id, message.stored(),
                                         author_id=member.id, source=source)
        except Exception:  # noqa: BLE001 - the message is out: never report it as failed
            logger.error("Custom message %s sent but not recorded", sent.id, exc_info=True,
                         extra={"guild_id": guild.id, "channel_id": channel.id})
        await self._log(guild, "custom_message_send", member, channel, sent.id, message)
        return sent

    async def edit(self, guild: discord.Guild, member: discord.Member, channel,
                   message_id: int, payload: Any) -> None:
        check_channel_type(channel)
        message = _parse(payload)
        row = await self.db.get_custom_message(guild.id, message_id)
        if row is None or row["channel_id"] != channel.id:
            raise MessageError("not_custom")
        try:
            await channel.get_partial_message(message_id).edit(
                view=layout(message),
                allowed_mentions=allowed_mentions(member, channel, message))
        except discord.NotFound:
            await self.db.mark_custom_message_deleted(message_id)
            raise MessageError("message_gone") from None
        except discord.HTTPException as error:
            _rejected(error)
            raise
        await self.db.update_custom_message(message_id, message.stored(), user_id=member.id)
        await self._log(guild, "custom_message_edit", member, channel, message_id, message)

    async def _log(self, guild, event: str, member, channel, message_id: int,
                   message: model.CustomMessage) -> None:
        """One entry in the server's own logs (module Logs)."""
        try:
            from core.serverlogs.listeners.custom_messages import write
            cog = self.bot.get_cog("ServerLogs")
            if cog is not None:
                await write(cog.service, guild, event, member, channel, message_id,
                            "\n".join(model.all_texts(message)))
        except Exception:  # noqa: BLE001 - a log never costs the message
            logger.warning("Custom message event %s not logged", event, exc_info=True)


def _parse(payload: Any) -> model.CustomMessage:
    try:
        return model.parse(payload)
    except model.InvalidMessage as error:
        raise MessageError("invalid_message", problem=error.code, field=error.field) from None


def _rejected(error: discord.HTTPException) -> None:
    """Discord refused the content itself (an address it cannot load, an unknown emoji)."""
    if error.status == 400 and error.code == 50035:  # invalid form body
        raise MessageError("rejected", detail=str(error.text or "")[:200]) from None
