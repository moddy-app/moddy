"""``/someone``: mention a random member who has already talked in the server.

The member cache cannot answer "who has already talked": discord.py does not
cache the authors of messages, and guilds are not chunked at startup. Discord's
own message search does, for the whole history and with nothing stored on our
side. Several moments are drawn at random in the life of the server, and one
author among the messages sent just before them. Each author counts once, however
much they talk, and the last people drawn are avoided: two very talkative members
do not come out every time.
"""

import asyncio
import logging
import random
from collections import deque
from datetime import timedelta
from typing import Deque, Dict, List, Optional, Set

import discord
from discord import app_commands
from discord.ext import commands

from utils.errors import NotFound
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member

HELP_CATEGORY = "general"

logger = logging.getLogger("moddy.cogs.someone")

#: Moments always mixed together, and moments drawn at most when they only gave
#: people who left, cannot see the channel or were drawn recently. The first one
#: is always "now".
MIN_MOMENTS = 3
MAX_MOMENTS = 6
#: Authors looked up per draw (each may cost one REST call).
CANDIDATES_PER_DRAW = 8
#: Without the search: the last week of the channel. A busy channel has far too
#: many messages in a week to read them all, so blocks of 100 (one REST call
#: each) are read now and at random moments of that week.
FALLBACK_PERIOD = timedelta(days=7)
FALLBACK_MOMENTS = 10
#: How many of the last people drawn in a server are avoided.
RECENT_PICKS = 10
#: Longest wait, in seconds, for Discord to build the search index (202).
MAX_INDEX_WAIT = 3.0
#: What a member wrote themselves: a join or boost message is not talking.
_TALK_TYPES = {discord.MessageType.default.value, discord.MessageType.reply.value}


async def _search(bot, guild: discord.Guild, before_id: int) -> Optional[List[dict]]:
    """The 25 member messages sent just before a snowflake, or ``None`` when
    the index is not ready."""
    route = discord.http.Route("GET", "/guilds/{guild_id}/messages/search", guild_id=guild.id)
    params = {"author_type": "user", "max_id": str(before_id), "limit": "25",
              "sort_by": "timestamp", "sort_order": "desc", "include_nsfw": "true"}
    for last_try in (False, True):
        data = await bot.http.request(route, params=params)
        if "messages" in data:
            return [message for group in data["messages"] for message in group]
        if not last_try:
            await asyncio.sleep(min(float(data.get("retry_after") or 1), MAX_INDEX_WAIT))
    return None


def _authors(messages: List[dict]) -> Set[int]:
    """Distinct people who wrote these messages."""
    return {int(m["author"]["id"]) for m in messages
            if m.get("type") in _TALK_TYPES and not m.get("webhook_id")
            and not m["author"].get("bot")}


async def _pick(guild: discord.Guild, channel, user_ids: Set[int],
                rejected: Set[int]) -> Optional[discord.Member]:
    """A random one of these people who is still here and can see the channel."""
    pool = list(user_ids - rejected)
    random.shuffle(pool)
    for user_id in pool[:CANDIDATES_PER_DRAW]:
        member = await get_or_fetch_member(guild, user_id)
        if member is not None and not member.bot \
                and channel.permissions_for(member).view_channel:
            return member
        rejected.add(user_id)
    return None


async def _channel_authors(channel) -> Set[int]:
    """Who talked in this channel, sampled over the last week."""
    now = discord.utils.utcnow()
    moments = [None] + [now - FALLBACK_PERIOD * random.random()
                        for _ in range(FALLBACK_MOMENTS - 1)]
    authors: Set[int] = set()
    try:
        for before in moments:
            async for m in channel.history(limit=100, before=before):
                if m.type.value in _TALK_TYPES and not m.author.bot and not m.webhook_id:
                    authors.add(m.author.id)
    except discord.HTTPException as e:
        logger.info("Channel history unavailable: %s", e, extra={"channel_id": channel.id})
    return authors


async def pick_someone(bot, guild: discord.Guild, channel,
                       recent: Deque[int]) -> Optional[discord.Member]:
    """A random member who has already talked, or ``None``.

    People in ``recent`` only come out when there is nobody else.
    """
    authors: Set[int] = set()
    rejected: Set[int] = set()
    now = discord.utils.utcnow()
    age = (now - guild.created_at).total_seconds()
    try:
        for moment in range(1, MAX_MOMENTS + 1):
            back = random.uniform(0, age) if moment > 1 else 0
            before_id = discord.utils.time_snowflake(now - timedelta(seconds=back), high=True)
            messages = await _search(bot, guild, before_id)
            if messages is None:
                break
            authors |= _authors(messages)
            if moment >= MIN_MOMENTS:
                member = await _pick(guild, channel, authors - set(recent), rejected)
                if member is not None:
                    return member
    except discord.HTTPException as e:
        logger.info("Message search unavailable: %s", e, extra={"guild_id": guild.id})

    # Search unavailable or not enough: add the people who talked in this channel.
    authors |= await _channel_authors(channel)
    return (await _pick(guild, channel, authors - set(recent), rejected)
            or await _pick(guild, channel, authors, rejected))


class Someone(commands.Cog):
    """The /someone command."""

    def __init__(self, bot):
        self.bot = bot
        #: guild id -> last people drawn (lost on restart, on purpose).
        self._recent: Dict[int, Deque[int]] = {}

    @app_commands.command(name="someone", description="Mention a random member of the server")
    @app_commands.guild_only()
    async def someone_command(self, interaction: discord.Interaction):
        """Answers publicly with the mention and nothing else."""
        await interaction.response.defer(thinking=True)
        recent = self._recent.setdefault(interaction.guild_id, deque(maxlen=RECENT_PICKS))
        member = await pick_someone(self.bot, interaction.guild, interaction.channel, recent)
        if member is None:
            raise NotFound(description=t("commands.someone.nobody",
                                         locale=i18n.get_user_locale(interaction)))
        recent.append(member.id)
        await interaction.followup.send(
            member.mention, allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[member]))


async def setup(bot):
    await bot.add_cog(Someone(bot))
