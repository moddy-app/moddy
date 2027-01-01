"""The team's copy of a conversation with Brocoli in DMs: a thread in the
configuration-help channel, one per person and server.

It hangs from the card of their last request about that server when there is one,
from a line of its own otherwise. The opening message tells the person the team can
read the conversation, and ``/privacy`` deletes the thread with the rest.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Tuple

import discord

import config
from db.repositories.support_requests import KIND_CONFIG_HELP
from services.support_request_service import STAFF_PANEL_LOCALE
from utils.i18n import t

logger = logging.getLogger('moddy.brocoli.copy')

#: ``users.data``: server id -> ``{"id": thread, "own": bool}``. ``own`` when the
#: message it hangs from is ours to delete too, and not the card of a request.
THREADS_PATH = "brocoli_threads"

ARCHIVE_MINUTES = 4320


class CopiedChannel:
    """A DM that remembers what Moddy writes in it."""

    def __init__(self, channel, *lines: str):
        self._channel = channel
        self.lines: List[str] = list(lines)

    def typing(self):
        return self._channel.typing()

    async def send(self, content=None, *, view=None, **kwargs):
        message = await self._channel.send(content, view=view, **kwargs) if content \
            else await self._channel.send(view=view, **kwargs)
        self.says(content or view_text(view))
        return message

    def says(self, text: str) -> None:
        self.lines.append(f"**Brocoli**\n{text}")


def view_text(view) -> str:
    return "\n".join(item.content for item in view.walk_children()
                     if isinstance(item, discord.ui.TextDisplay))


def person_says(user, text: str) -> str:
    return f"**{discord.utils.escape_markdown(user.display_name)}**\n{text}"


async def copy(bot, user, guild_id: int, lines: List[str]) -> None:
    """Add ``lines`` to the thread. Never raises: the conversation goes on without it."""
    from services.modmail_service import split_text

    try:
        thread = await _thread(bot, user, guild_id)
        if thread is None:
            return
        for line in lines:
            for part in split_text(line):
                await thread.send(part, suppress_embeds=True,
                                  allowed_mentions=discord.AllowedMentions.none())
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Brocoli] conversation of %s not copied: %s", user.id, exc,
                       exc_info=not isinstance(exc, discord.HTTPException))


async def _stored(bot, user_id: int) -> Dict[str, Any]:
    row = await bot.db.find_user(user_id)
    return ((row or {}).get("data") or {}).get(THREADS_PATH) or {}


async def _thread(bot, user, guild_id: int):
    stored = await _stored(bot, user.id)
    known = stored.get(str(guild_id))
    if known:
        try:
            return bot.get_channel(known["id"]) or await bot.fetch_channel(known["id"])
        except discord.NotFound:
            pass  # deleted by the team: start another
    channel = bot.get_channel(config.MODDY_CONFIG_HELP_CHANNEL_ID)
    if channel is None:
        logger.warning("[Brocoli] configuration-help channel unavailable, nothing copied")
        return None

    guild = bot.get_guild(guild_id)
    server = guild.name if guild else str(guild_id)
    name = f"{user.display_name} · {server}"[:100]
    thread, own = await _on_request(bot, channel, user.id, guild_id, name), False
    if thread is None:
        own = True
        starter = await channel.send(
            t("brocoli.dm.copy", locale=STAFF_PANEL_LOCALE, user=f"<@{user.id}>",
              user_id=user.id, server=server.replace("`", "'"), guild_id=guild_id),
            allowed_mentions=discord.AllowedMentions.none())
        thread = await starter.create_thread(name=name, auto_archive_duration=ARCHIVE_MINUTES)
    await bot.db.update_user_data(
        user.id, THREADS_PATH, {**stored, str(guild_id): {"id": thread.id, "own": own}})
    return thread


async def _on_request(bot, channel, user_id: int, guild_id: int, name: str):
    """A thread under the card of their last request, if it has none yet."""
    requests = await bot.db.list_support_requests(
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


async def threads_of(bot, user_id: int) -> List[Tuple[int, bool]]:
    return [(entry["id"], entry["own"]) for entry in (await _stored(bot, user_id)).values()]


async def delete(bot, threads: List[Tuple[int, bool]]) -> None:
    """Erase the copies (``/privacy``)."""
    for thread_id, own in threads:
        try:
            thread = bot.get_channel(thread_id) or await bot.fetch_channel(thread_id)
            parent = bot.get_channel(thread.parent_id)
            await thread.delete()
            if own and parent is not None:
                # A thread has the id of the message it hangs from.
                await parent.get_partial_message(thread_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            logger.warning("Brocoli thread %s not deleted: %s", thread_id, exc)
