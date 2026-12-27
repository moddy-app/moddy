"""Posting and editing a custom message (MDY-231).

The dashboard ends here, through the actions of
``services/custom_message_actions.py``. See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

import discord

from core.custommessages import model
from services.custom_message_effects import EffectRefused, Presser, check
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


#: The webhook Moddy creates in a channel for the messages with their own sender.
WEBHOOK_NAME = "Moddy Messages"


def webhook_host(channel):
    """Where the webhook of ``channel`` lives: a thread uses its parent's."""
    return getattr(channel, "parent", None) if isinstance(channel, discord.Thread) else channel


class CustomMessageService:
    def __init__(self, bot):
        self.bot = bot
        self.presser = Presser(bot)
        self._webhook_locks: Dict[int, asyncio.Lock] = {}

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
        await self._check_effects(guild, member, message)
        mentions = allowed_mentions(member, channel, message)
        webhook = None
        if message.sender is not None:
            _check_webhook_rights(channel, member, author=True)
            webhook = await self._webhook(channel)
        try:
            if webhook is None:
                sent = await channel.send(view=layout(message), allowed_mentions=mentions)
            else:
                sender = message.sender
                sent = await webhook.send(
                    view=layout(message), allowed_mentions=mentions, wait=True,
                    username=sender.name or guild.me.display_name,
                    avatar_url=sender.avatar_url or guild.me.display_avatar.url,
                    **_in_thread(channel))
        except discord.HTTPException as error:
            _rejected(error)
            raise
        try:
            await db.save_custom_message(sent.id, guild.id, channel.id, message.stored(),
                                         author_id=member.id, source=source,
                                         webhook_id=webhook.id if webhook else None)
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
        await self._check_effects(guild, member, message, row.get("payload"))
        # Discord never changes the name or picture of a posted message.
        message.sender = _stored_sender(row.get("payload"))
        mentions = allowed_mentions(member, channel, message)
        webhook_id = row.get("webhook_id")
        try:
            if webhook_id is None:
                await channel.get_partial_message(message_id).edit(
                    view=layout(message), allowed_mentions=mentions)
            else:
                _check_webhook_rights(channel, member, author=False)
                webhook = await self._webhook(channel, webhook_id)
                await webhook.edit_message(message_id, view=layout(message),
                                           allowed_mentions=mentions, **_in_thread(channel))
        except discord.NotFound:
            await self.db.mark_custom_message_deleted(message_id)
            raise MessageError("message_gone") from None
        except discord.HTTPException as error:
            _rejected(error)
            raise
        await self.db.update_custom_message(message_id, message.stored(), user_id=member.id)
        await self._log(guild, "custom_message_edit", member, channel, message_id, message)

    async def _check_effects(self, guild, member, message, previous: Any = None) -> None:
        try:
            await check(self.bot, guild, member, message, previous)
        except EffectRefused as error:
            raise MessageError(error.code, **error.info) from None

    async def _webhook(self, channel, webhook_id: Optional[int] = None) -> discord.Webhook:
        """Moddy's webhook of ``channel``, created if needed; or the one a
        message was posted with, which nothing can replace."""
        host = webhook_host(channel)
        if host is None:
            raise MessageError("webhook_gone")
        async with self._webhook_locks.setdefault(host.id, asyncio.Lock()):
            for webhook in await host.webhooks():
                # Discord only gives Moddy the token of its own webhooks.
                if webhook.token and (webhook.id == webhook_id if webhook_id
                                      else webhook.name == WEBHOOK_NAME):
                    return webhook
            if webhook_id is not None:
                raise MessageError("webhook_gone")
            try:
                return await host.create_webhook(name=WEBHOOK_NAME, reason="Custom messages")
            except discord.HTTPException as error:
                if error.code == 30007:  # 15 webhooks in this channel already
                    raise MessageError("webhook_limit") from None
                raise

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


def _in_thread(channel) -> Dict[str, Any]:
    return {"thread": channel} if isinstance(channel, discord.Thread) else {}


def _stored_sender(payload: Any) -> Optional[model.Sender]:
    try:
        return model.parse(payload).sender
    except model.InvalidMessage:
        return None


def _check_webhook_rights(channel, member, *, author: bool) -> None:
    """Speaking under another name is what Manage Webhooks allows on Discord."""
    host = webhook_host(channel)
    if host is None:
        raise MessageError("webhook_gone")
    if author and channel_missing(host, member, ["manage_webhooks"]):
        raise MessageError("webhook_author")
    if channel_missing(host, channel.guild.me, ["manage_webhooks"]):
        raise MessageError("webhook_bot")


def _rejected(error: discord.HTTPException) -> None:
    """Discord refused the content itself (an address it cannot load, an unknown emoji)."""
    if error.status == 400 and error.code == 50035:  # invalid form body
        raise MessageError("rejected", detail=str(error.text or "")[:200]) from None
