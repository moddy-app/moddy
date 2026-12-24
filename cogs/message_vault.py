"""Message vault — Discord wiring (capture + lifecycle).

Captures new messages and edits in servers whose logs record message
deletions or edits, and erases a server's history when Moddy is removed from
it. Storage, crypto and lookups live in ``services/message_vault_service.py``;
the log builders read it back (``core/serverlogs/listeners/messages.py``).
See docs/features/MESSAGE_VAULT.md.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import discord
from discord.ext import commands

from core.messagevault.records import MessageRecord
from core.messagevault.snowflake import datetime_to_ms, snowflake_ms
from services.message_vault_service import MessageVaultService

logger = logging.getLogger("moddy.cogs.message_vault")

#: The log events whose content the vault exists for.
VAULT_EVENTS = ("message_delete", "message_edit", "message_bulk_delete")

_CONTENT_TYPES = (discord.MessageType.default, discord.MessageType.reply)


class MessageVault(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.service = MessageVaultService.from_config(bot)
        bot.message_vault = self.service

    async def cog_load(self) -> None:
        try:
            await self.service.start()
        except Exception as e:  # noqa: BLE001 - the bot runs without the vault
            logger.error(f"[Vault] Start failed: {e}", exc_info=True)

    async def cog_unload(self) -> None:
        await self.service.stop()
        if getattr(self.bot, "message_vault", None) is self.service:
            self.bot.message_vault = None

    # ------------------------------------------------------------------ #
    # Should this message be kept?
    # ------------------------------------------------------------------ #

    async def _logs_module(self, guild: discord.Guild):
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return None
        try:
            module = await manager.get_module_instance(guild.id, "logs")
        except Exception:  # noqa: BLE001
            return None
        if module is None or not module.enabled:
            return None
        if not any(module.is_event_logged(event) for event in VAULT_EVENTS):
            return None
        return module

    async def _wanted(self, guild: Optional[discord.Guild], channel, author) -> bool:
        if guild is None or not self.service.enabled:
            return False
        if author is not None and self.bot.user is not None and author.id == self.bot.user.id:
            return False
        module = await self._logs_module(guild)
        if module is None:
            return False
        if channel is not None and module.is_ignored_channel(channel):
            return False
        if author is not None and module.is_ignored_actor(author):
            return False
        return True

    # ------------------------------------------------------------------ #
    # Listeners
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        try:
            if message.type not in _CONTENT_TYPES or message.webhook_id is not None:
                return
            if not (message.content or message.attachments or message.stickers):
                return
            if not await self._wanted(message.guild, message.channel, message.author):
                return
            self.service.capture(record_from_message(message))
        except Exception as e:  # noqa: BLE001 - never break the gateway handler
            logger.warning(f"[Vault] Capture failed: {e}")

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        try:
            if payload.guild_id is None or not self.service.enabled:
                return
            data = payload.data or {}
            edited_ms = _iso_ms(data.get("edited_timestamp"))
            if edited_ms is None or "content" not in data:
                return  # an embed unfurl, a pin...: not an edit by the author
            if data.get("webhook_id"):
                return
            guild = self.bot.get_guild(payload.guild_id)
            if guild is None:
                return
            author_data = data.get("author") or {}
            author_id = int(author_data.get("id") or 0)
            if not author_id:
                return
            author = guild.get_member(author_id)
            channel = guild.get_channel_or_thread(payload.channel_id)
            if author is None:
                author = _AuthorStub(author_id, bool(author_data.get("bot")))
            if not await self._wanted(guild, channel, author):
                return
            record = record_from_data(payload.guild_id, payload.message_id, data, edited_ms)
            await self.service.capture_edit(record)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Vault] Edit capture failed: {e}")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        """Moddy left: nothing of that server needs to stay readable."""
        if not self.service.enabled:
            return
        try:
            await self.service.erase(guild_id=guild.id, source="guild_remove")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Vault] Erasure on guild remove failed for {guild.id}: {e}")


class _AuthorStub:
    """Enough of a user for the ignore checks when the member is not cached."""

    def __init__(self, user_id: int, bot: bool):
        self.id = user_id
        self.bot = bot
        self.roles = []


def record_from_message(message: discord.Message) -> MessageRecord:
    author = message.author
    reference = message.reference
    return MessageRecord(
        message_id=message.id,
        guild_id=message.guild.id,
        channel_id=message.channel.id,
        author_id=author.id,
        author_name=str(getattr(author, "name", "") or ""),
        author_bot=bool(getattr(author, "bot", False)),
        content=message.content or "",
        attachments=[(a.filename, a.size or 0, a.content_type or "")
                     for a in message.attachments],
        stickers=[s.name for s in message.stickers],
        reply_to=reference.message_id if reference and reference.message_id else None,
        locator_ms=snowflake_ms(message.id),
    )


def record_from_data(guild_id: int, message_id: int, data: dict, edited_ms: int) -> MessageRecord:
    author = data.get("author") or {}
    reference = data.get("message_reference") or {}
    return MessageRecord(
        message_id=int(message_id),
        guild_id=int(guild_id),
        channel_id=int(data.get("channel_id") or 0),
        author_id=int(author.get("id") or 0),
        author_name=str(author.get("username") or ""),
        author_bot=bool(author.get("bot")),
        content=str(data.get("content") or ""),
        attachments=[(str(a.get("filename") or ""), int(a.get("size") or 0),
                      str(a.get("content_type") or ""))
                     for a in data.get("attachments") or []],
        stickers=[str(s.get("name") or "") for s in data.get("sticker_items") or []],
        reply_to=int(reference["message_id"]) if reference.get("message_id") else None,
        locator_ms=edited_ms,
    )


def _iso_ms(value) -> Optional[int]:
    if not value:
        return None
    try:
        return datetime_to_ms(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


async def setup(bot):
    await bot.add_cog(MessageVault(bot))
