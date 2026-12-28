"""Deleting a typed command takes Moddy's answer with it.

Which messages answer which line is kept in memory and in Redis, so that it
survives a restart. Message and channel ids only, for ``TTL`` seconds.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from contextlib import contextmanager
from typing import Iterable, List, Optional

import discord

logger = logging.getLogger("moddy.text_commands.replies")

TTL = 7 * 24 * 3600
_KEY = "moddy:text:replies:"
_MAX_IN_MEMORY = 5000


class ReplyTracker:
    """``bot.text_commands.replies``."""

    def __init__(self, bot):
        self.bot = bot
        self._replies: "OrderedDict[int, list]" = OrderedDict()  # source -> [[channel, reply]]
        self._running: dict = {}  # source -> commands running for it
        self._gone: set = set()   # sources deleted while still running
        # Lines Moddy itself removes (command-only channels): answers stay, and
        # the message stays readable for its "Open" button.
        self.kept: "OrderedDict[int, discord.Message]" = OrderedDict()

    def keep(self, source: discord.Message) -> None:
        self.kept[source.id] = source
        while len(self.kept) > _MAX_IN_MEMORY:
            self.kept.popitem(last=False)

    @contextmanager
    def running(self, source_id: int):
        """A line deleted before its answer is sent still takes the answer."""
        self._running[source_id] = self._running.get(source_id, 0) + 1
        try:
            yield
        finally:
            self._running[source_id] -= 1
            if not self._running[source_id]:
                del self._running[source_id]
                self._gone.discard(source_id)

    async def record(self, source_id: int, reply: discord.Message, channel_id: int) -> None:
        if source_id in self._gone:
            await self._delete(channel_id, reply.id)
            return
        entries = self._replies.setdefault(source_id, [])
        entries.append([channel_id, reply.id])
        while len(self._replies) > _MAX_IN_MEMORY:
            self._replies.popitem(last=False)
        redis = getattr(self.bot, "redis", None)
        if redis is not None:
            try:
                await redis.set(f"{_KEY}{source_id}", json.dumps(entries), ex=TTL)
            except Exception as exc:  # noqa: BLE001 - memory still holds it
                logger.debug("Could not store the answers of %s: %s", source_id, exc)

    async def deleted(self, source_ids: Iterable[int]) -> None:
        """Messages were deleted: delete what answered them (never raises)."""
        source_ids = [i for i in source_ids if i not in self.kept]
        self._gone.update(i for i in source_ids if i in self._running)
        found = {i: self._replies.pop(i) for i in source_ids if i in self._replies}
        found.update(await self._stored(source_ids, found))
        for entries in found.values():
            for channel_id, reply_id in entries:
                await self._delete(channel_id, reply_id)

    async def _stored(self, source_ids: List[int], found: dict) -> dict:
        redis = getattr(self.bot, "redis", None)
        if redis is None or not source_ids:
            return {}
        try:
            values = await redis.mget([f"{_KEY}{i}" for i in source_ids])
            hits = {i: json.loads(v) for i, v in zip(source_ids, values) if v}
            if hits:
                await redis.delete(*[f"{_KEY}{i}" for i in hits])
        except Exception as exc:  # noqa: BLE001 - a Redis outage costs this only
            logger.debug("Could not read the answers of deleted messages: %s", exc)
            return {}
        return {i: v for i, v in hits.items() if i not in found}

    async def _delete(self, channel_id: int, message_id: int) -> None:
        channel = self.bot.get_partial_messageable(channel_id)
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.HTTPException as exc:  # already gone, or channel lost
            logger.debug("Could not delete the answer %s: %s", message_id, exc)
