"""The team's side of a conversation with Brocoli in DMs: a thread in the
configuration-help channel, one per person and server.

It works like a modmail, whose relay it uses (``services/modmail_service.py``): what
the person writes is posted under their name, what the team writes reaches their DM
signed, with files, replies, edits and deletions; ``//`` starts a note. Writing does
not silence Brocoli: **Take over** does, until **Hand back to Brocoli**. When no
conversation with Brocoli is running, whoever writes takes over by writing.

``brocoli_threads`` holds who each thread is about and whether the team answers
(``team``). The opening message tells the person the team can read and answer.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

import discord

import config
from db.repositories.support_requests import KIND_CONFIG_HELP
from services.support_request_service import STAFF_PANEL_LOCALE
from utils.i18n import t

logger = logging.getLogger('moddy.brocoli.threads')

ARCHIVE_MINUTES = 4320
SOURCE = "brocoli"

_NO_MENTIONS = discord.AllowedMentions.none()


class CopiedChannel:
    """The DM during a turn: remembers what Brocoli writes in it, for the thread.
    ``muted`` once the team has taken over: what was still coming is dropped."""

    def __init__(self, channel):
        self._channel = channel
        self.muted = False
        self.sent: List[Tuple[Optional[int], str]] = []

    def typing(self):
        return self._channel.typing()

    async def send(self, content=None, *, view=None, **kwargs):
        if self.muted:
            return None
        message = await self._channel.send(content, **kwargs) if content \
            else await self._channel.send(view=view, **kwargs)
        self.sent.append((message.id, content or view_text(view)))
        return message


def view_text(view) -> str:
    return "\n".join(item.content for item in view.walk_children()
                     if isinstance(item, discord.ui.TextDisplay))


def is_team_thread(channel: Any) -> bool:
    return isinstance(channel, discord.Thread) \
        and channel.parent_id == config.MODDY_CONFIG_HELP_CHANNEL_ID


class BrocoliThreads:
    def __init__(self, bot):
        self.bot = bot

    # ------------------------------------------------------------------ #
    # Which conversation
    # ------------------------------------------------------------------ #
    async def hide_notice(self, message: discord.Message) -> None:
        """Delete Discord's "Moddy started a thread" in the team's channel: the card
        above already shows the thread, which is not touched."""
        if message.type is not discord.MessageType.thread_created \
                or message.channel.id != config.MODDY_CONFIG_HELP_CHANNEL_ID \
                or message.author.id != self.bot.user.id:
            return
        try:
            await message.delete()
        except discord.HTTPException as exc:
            logger.info("[Brocoli] thread notice %s not deleted: %s", message.id, exc)

    def is_thread(self, channel_id: int) -> bool:
        return is_team_thread(self.bot.get_channel(channel_id))

    async def conversation(self, thread_id: int) -> Optional[Dict[str, Any]]:
        """A thread as the modmail relay reads a ticket. ``None`` when it is not one
        of ours, or cannot be reached."""
        return await self._load(await self.bot.db.get_brocoli_thread(thread_id))

    async def about(self, user_id: int, guild_id: int) -> Optional[Dict[str, Any]]:
        return await self._load(await self.bot.db.find_brocoli_thread(user_id, guild_id))

    async def _load(self, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        thread_id = row["thread_id"]
        try:
            thread = self.bot.get_channel(thread_id) or await self.bot.fetch_channel(thread_id)
        except discord.NotFound:  # deleted by the team: the next message starts another
            await self.bot.db.delete_brocoli_thread(thread_id)
            return None
        except discord.HTTPException as exc:
            logger.warning("[Brocoli] thread %s unavailable: %s", thread_id, exc)
            return None
        return {"source": SOURCE, "status": "open", "channel_id": thread_id, "channel": thread,
                "owner_id": row["user_id"], "guild_id": row["guild_id"], "team": row["team"]}

    async def _open(self, user, guild_id: int) -> Optional[Dict[str, Any]]:
        known = await self.about(user.id, guild_id)
        if known is not None:
            return known
        channel = self.bot.get_channel(config.MODDY_CONFIG_HELP_CHANNEL_ID)
        if channel is None:
            logger.warning("[Brocoli] configuration-help channel unavailable, nothing copied")
            return None
        from utils.brocoli_dm_views import thread_card

        guild = self.bot.get_guild(guild_id)
        server = guild.name if guild else str(guild_id)
        name = f"{user.display_name} · {server}"[:100]
        thread, own = await self._on_request(channel, user.id, guild_id, name), False
        if thread is None:
            own = True
            starter = await channel.send(
                t("brocoli.dm.thread.starter", locale=STAFF_PANEL_LOCALE, user=f"<@{user.id}>",
                  user_id=user.id, server=server.replace("`", "'"), guild_id=guild_id),
                allowed_mentions=_NO_MENTIONS)
            thread = await starter.create_thread(name=name, auto_archive_duration=ARCHIVE_MINUTES)
        await self.bot.db.save_brocoli_thread(thread.id, user.id, guild_id, own)
        await thread.send(view=thread_card("intro", STAFF_PANEL_LOCALE),
                          allowed_mentions=_NO_MENTIONS)
        return {"source": SOURCE, "status": "open", "channel_id": thread.id, "channel": thread,
                "owner_id": user.id, "guild_id": guild_id, "team": False}

    async def _on_request(self, channel, user_id: int, guild_id: int, name: str):
        """A thread under the card of their last request, if it has none yet."""
        requests = await self.bot.db.list_support_requests(
            kind=KIND_CONFIG_HELP, user_id=user_id, limit=10)
        card = next((r["message_id"] for r in requests if r["guild_id"] == guild_id
                     and r["channel_id"] == channel.id and r["message_id"]), None)
        if card is None:
            return None
        try:
            return await channel.get_partial_message(card).create_thread(
                name=name, auto_archive_duration=ARCHIVE_MINUTES)
        except discord.Forbidden:
            raise
        except discord.HTTPException as exc:  # card deleted, or already a thread of the team
            logger.info("[Brocoli] no thread under the card %s: %s", card, exc)
            return None

    # ------------------------------------------------------------------ #
    # Into the thread. Nothing here may cost the person their answer.
    # ------------------------------------------------------------------ #
    async def from_person(self, message, guild_id: int) -> Optional[Dict[str, Any]]:
        """Copy what the person wrote while Brocoli answers."""
        try:
            async with self.bot.modmail._lock(message.author.id):
                conversation = await self._open(message.author, guild_id)
                if conversation is not None:
                    await self.bot.modmail._relay_from_member(message, conversation)
                return conversation
        except Exception as exc:  # noqa: BLE001
            self._not_copied(message.author.id, exc)
            return None

    async def from_request(self, user, guild_id: int, text: str) -> Optional[Dict[str, Any]]:
        """The same for words that are not a message of this DM: a request."""
        try:
            async with self.bot.modmail._lock(user.id):
                conversation = await self._open(user, guild_id)
            if conversation is not None:
                name = discord.utils.escape_markdown(user.display_name)
                await self._write(conversation, [(None, text)], name)
            return conversation
        except Exception as exc:  # noqa: BLE001
            self._not_copied(user.id, exc)
            return None

    async def from_brocoli(self, conversation: Optional[Dict[str, Any]],
                           sent: Sequence[Tuple[Optional[int], str]]) -> None:
        if conversation is None:
            return
        try:
            await self._write(conversation, sent, "Brocoli")
        except Exception as exc:  # noqa: BLE001
            self._not_copied(conversation["owner_id"], exc)

    async def _write(self, conversation, sent, name: str) -> None:
        from services.modmail_service import split_text

        for dm_message, text in sent:
            copies = [await conversation["channel"].send(
                part, suppress_embeds=True, allowed_mentions=_NO_MENTIONS)
                for part in split_text(f"**{name}**\n{text}")]
            if dm_message is not None:
                # So that a reply to it is a reply on the other side too.
                await self.bot.db.add_modmail_links(
                    conversation["channel_id"], [(copy.id, dm_message) for copy in copies],
                    from_member=False, user_id=conversation["owner_id"])

    async def say(self, conversation: Dict[str, Any], kind: str, **values: str) -> None:
        """One of Moddy's own lines in the thread, with the button that fits."""
        from utils.brocoli_dm_views import thread_card

        try:
            await conversation["channel"].send(
                view=thread_card(kind, STAFF_PANEL_LOCALE, **values),
                allowed_mentions=_NO_MENTIONS)
        except discord.HTTPException as exc:
            self._not_copied(conversation["owner_id"], exc)

    @staticmethod
    def _not_copied(user_id: int, exc: Exception) -> None:
        logger.warning("[Brocoli] conversation of %s not copied: %s", user_id, exc,
                       exc_info=not isinstance(exc, discord.HTTPException))

    # ------------------------------------------------------------------ #
    # Erasure (``/privacy``)
    # ------------------------------------------------------------------ #
    async def delete(self, rows: Sequence[Dict[str, Any]]) -> None:
        for row in rows:
            thread_id = row["thread_id"]
            try:
                thread = self.bot.get_channel(thread_id) \
                    or await self.bot.fetch_channel(thread_id)
                parent = self.bot.get_channel(thread.parent_id)
                await thread.delete()
                if row["own"] and parent is not None:
                    # A thread has the id of the message it hangs from.
                    await parent.get_partial_message(thread_id).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                logger.warning("Brocoli thread %s not deleted: %s", thread_id, exc)
